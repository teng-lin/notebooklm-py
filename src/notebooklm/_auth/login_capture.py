"""Prepare an exported browser session for profile replacement."""

from __future__ import annotations

import logging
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
    _url_only_extraction_failure,
    extract_csrf_from_html,
    extract_session_id_from_html,
)
from .mint_service import KEEPALIVE_ROTATE_URL
from .profile_document import ProfileDocument
from .storage import filter_storage_state_cookies_by_domain_policy

logger = logging.getLogger("notebooklm.auth")


@dataclass(frozen=True, repr=False)
class PreparedLoginCapture:
    state: dict[str, Any]
    verified: bool


def prepare_verified_login_capture(
    state: dict[str, Any],
    *,
    include_domains: set[str] | None,
    authuser: int = 0,
    account_email: str | None = None,
    page_html: str | None = None,
) -> PreparedLoginCapture | None:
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
        if (
            not is_notebooklm_app_host(final_url)
            or _url_only_extraction_failure(final_url, redirect_urls) is not None
        ):
            return None
        extract_csrf_from_html(response.text, final_url, redirect_urls=redirect_urls)
        extract_session_id_from_html(response.text, final_url, redirect_urls=redirect_urls)
        decision = decide_cookie_merge(
            stored=ProfileDocument.decode(filtered),
            observation=CookieJar.from_httpx(client.cookies),
            baseline=pair.baseline,
            recovery_observation=None,
        )
        if any(key.name in _AUTH_MATERIAL_COOKIE_NAMES for key in decision.rejected):
            return None
        if decision.document is not None:
            filtered = decision.document.to_json()
        verified_state = filter_storage_state_cookies_by_domain_policy(
            filtered, include_domains=include_domains
        )
        _build_cookie_pair_from_storage_state(verified_state, require_routable=False)
        if not _storage_has_routable_cookie(verified_state, "SID"):
            return None
    except (httpx.HTTPError, ValueError) as exc:
        logger.debug("Could not verify browser capture without PSIDTS (%s)", type(exc).__name__)
        return None
    return PreparedLoginCapture(verified_state, verified=True)
