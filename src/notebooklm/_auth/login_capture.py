"""Prepare an exported browser session for profile replacement."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from .._env import get_base_url
from .._url_utils import is_notebooklm_app_host
from .account import authuser_query, extract_email_from_html
from .cookie_merge import decide_cookie_merge
from .cookie_policy import _AUTH_MATERIAL_COOKIE_NAMES
from .cookie_types import CookieJar
from .cookies import _build_cookie_pair_from_storage_state, _storage_has_routable_cookie
from .extraction import (
    _login_probe_url,
    _LoginRedirectError,
    _signed_out_probe_failure,
    _url_only_extraction_failure,
    extract_wiz_field,
)
from .mint_service import KEEPALIVE_ROTATE_URL
from .profile_document import ProfileDocument
from .storage import filter_storage_state_cookies_by_domain_policy


@dataclass(frozen=True, repr=False)
class PreparedLoginCapture:
    state: dict[str, Any] | None
    verified: bool = False
    diagnostic: str = ""


def prepare_verified_login_capture(
    state: dict[str, Any],
    *,
    include_domains: set[str] | None,
    authuser: int = 0,
    account_email: str | None = None,
    page_html: str | None = None,
) -> PreparedLoginCapture:
    """Verify captures without routable PSIDTS and return the state to persist."""
    from .._curl_cffi_transport import resolve_sync_transport_factory

    filtered = filter_storage_state_cookies_by_domain_policy(state, include_domains=include_domains)
    if _storage_has_routable_cookie(filtered, "__Secure-1PSIDTS", KEEPALIVE_ROTATE_URL):
        return PreparedLoginCapture(state, verified=False)
    if page_html and account_email is None:
        account_email = extract_email_from_html(page_html)

    url = f"{get_base_url()}/"
    if authuser or account_email:
        url = f"{url}?{authuser_query(authuser, account_email)}"
    try:
        pair = _build_cookie_pair_from_storage_state(filtered, require_routable=False)
        with resolve_sync_transport_factory()(cookies=pair.live) as client:
            response = client.get(url, follow_redirects=True, timeout=30.0)
            response.raise_for_status()
            final_url = str(response.url)
            redirect_urls = tuple(str(hop.url) for hop in response.history)
            failure = _url_only_extraction_failure(final_url, redirect_urls)
            on_app_host = is_notebooklm_app_host(final_url)
            csrf_token = extract_wiz_field(response.text, "SNlM0e", strict=False)
            session_id = extract_wiz_field(response.text, "FdrFJe", strict=False)
            if failure is None and on_app_host and not (csrf_token and session_id):
                probe = client.get(_login_probe_url(url), follow_redirects=True, timeout=30.0)
                probe.raise_for_status()
                failure = _signed_out_probe_failure(
                    final_url, str(probe.url), tuple(str(hop.url) for hop in probe.history)
                )
        if isinstance(failure, _LoginRedirectError):
            return PreparedLoginCapture(
                None, diagnostic="Google redirected the session to sign-in."
            )
        if failure is not None or not on_app_host:
            return PreparedLoginCapture(
                None, diagnostic="Google did not return the NotebookLM app."
            )
        if not (csrf_token and session_id):
            return PreparedLoginCapture(
                None, diagnostic="NotebookLM did not return the required session tokens."
            )
        decision = decide_cookie_merge(
            stored=ProfileDocument.decode(filtered),
            observation=CookieJar.from_httpx(client.cookies),
            baseline=pair.baseline,
            recovery_observation=None,
        )
        if any(key.name in _AUTH_MATERIAL_COOKIE_NAMES for key in decision.rejected):
            return PreparedLoginCapture(
                None, diagnostic="The response contained conflicting cookies."
            )
        if decision.document is not None:
            filtered = decision.document.to_json()
        verified_state = filter_storage_state_cookies_by_domain_policy(
            filtered, include_domains=include_domains
        )
        _build_cookie_pair_from_storage_state(verified_state, require_routable=False)
        if not _storage_has_routable_cookie(verified_state, "SID"):
            return PreparedLoginCapture(
                None, diagnostic="The verified session lost its usable SID."
            )
    except httpx.HTTPStatusError as exc:
        return PreparedLoginCapture(
            None, diagnostic=f"NotebookLM verification returned HTTP {exc.response.status_code}."
        )
    except httpx.HTTPError as exc:
        return PreparedLoginCapture(
            None, diagnostic=f"Network error contacting NotebookLM ({type(exc).__name__})."
        )
    except ValueError as exc:
        return PreparedLoginCapture(
            None,
            diagnostic=f"Could not read the session cookies or response ({type(exc).__name__}).",
        )
    return PreparedLoginCapture(verified_state, verified=True)
