"""Meta MCP tool: ``server_info``.

Reports the package version and a local auth-health probe so an agent can tell,
before any notebook call, whether the server is authenticated. The auth check
reuses the transport-neutral :func:`notebooklm._app.auth_check.run_auth_check`
core (storage-exists / JSON-valid / cookies-present / SID), driven against the
on-disk ``storage_state.json`` the runtime would actually load (no network
round-trip — ``test_fetch`` is off).

``server_info`` takes no notebook argument and is read-only. The storage path +
active profile are resolved via the neutral :mod:`notebooklm.paths` helpers, so
this module imports NO ``click`` / ``rich`` / ``cli``.

It also accepts an opt-in ``include_account`` flag that adds the account
notebook/source limits + the global output language (for an agent to pace against
quota and know which language artifacts generate in). That block requires a *live*
session, so it is off by default — the default call stays a fast, network-free
auth-health probe that works even when unauthenticated.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from fastmcp import Context
from pydantic import SkipValidation

from ..._app.auth_check import AuthCheckPlan, run_auth_check
from ..._app.master_token import inspect_master_token_status
from ..._version_info import version_string
from ...exceptions import NotebookLMError, ValidationError
from ...paths import get_storage_path, resolve_profile
from .._confirm import READ_ONLY
from .._context import get_chat_tasks, get_client, get_profile_state
from .._errors import mcp_errors, redact, tool_error_payload
from ..server import SERVER_NAME


def _no_env_auth_json() -> str:
    """Inline-auth reader for the neutral core.

    The MCP server authenticates from on-disk storage (``from_storage``), never
    from inline ``NOTEBOOKLM_AUTH_JSON``, so the plan always sets
    ``has_env_auth=False`` and this accessor is never invoked. It is wired only
    to satisfy the core's required keyword.
    """
    return ""  # pragma: no cover - unreachable while has_env_auth is False


async def _account_block(ctx: Context, *, authenticated: bool) -> dict[str, Any]:
    """Best-effort account identity + limits for quota pacing.

    ``email`` / ``authuser`` are the signed-in Google account, sourced from the
    client (in-memory ``AuthTokens`` → persisted metadata → a single live
    ``WIZ_global_data`` probe when authenticated). ``GET_USER_SETTINGS`` carries no
    identity, hence this separate source. ``client.get_account_email`` never raises
    for network/on-disk faults (degrades to ``None``); ``email`` is ``None`` only
    for pre-account-binding profiles that also can't be probed. The live probe is
    skipped when unauthenticated (``live_fallback=authenticated``) — identity is
    then whatever the profile has on disk.

    The limits/language fields need a *live* session. The local auth probe
    only proves on-disk storage health, not a live token, so ``include_account``
    can still hit an expired session. Rather than sink the whole ``server_info``
    response, that degrades to ``available: False`` with a short (scrubbed) reason
    (identity still included) — keeping the diagnostic useful.

    Acquiring the client can itself fail now that it is opened lazily (#2330), and
    that degrades the same way rather than propagating. ``server_info`` is the tool
    an agent reaches for when something is *already* wrong, so a broken session must
    not sink the version + local-auth diagnostics — which need no client at all and
    are the very fields that say what broke. An exception escaping to
    ``server_info``'s own ``mcp_errors()`` would discard exactly those.
    """
    try:
        client = await get_client(ctx)
    except NotebookLMError as exc:
        # Expected library failures retain their useful, scrubbed diagnostic.
        return {"email": None, "authuser": None, "available": False, "reason": redact(exc)}
    except Exception as exc:  # noqa: BLE001 - degrade, never sink the whole response
        # Unexpected exception text can contain arbitrary secrets/host details that
        # a denylist cannot reliably scrub. Reuse the MCP boundary's fixed message.
        return {
            "email": None,
            "authuser": None,
            "available": False,
            "reason": tool_error_payload(exc)["message"],
        }
    # Identity from a single source (the client). Never raises. ``live_fallback`` is
    # gated on ``authenticated`` — suppress the live WIZ probe when the session is
    # already known stale (it would just fail), so the unauth path stays network-free.
    identity: dict[str, Any] = {
        "email": await client.get_account_email(live_fallback=authenticated),
        "authuser": client.get_account_authuser(),
    }
    if not authenticated:
        return {**identity, "available": False, "reason": "not authenticated"}
    try:
        # Both account limits and output language ride one GET_USER_SETTINGS
        # response (#1724): a single fetch instead of two identical POSTs.
        settings = await client.settings.get_user_settings()
        limits, output_language = settings.limits, settings.output_language
    except NotebookLMError as exc:  # degrade, don't sink the whole response
        # Route through the shared scrubber (same chokepoint as every other MCP
        # error): a NotebookLMError on the auth/config path can carry the on-disk
        # storage path, and this tool must never leak the host FS layout to a
        # (possibly remote) caller. ``redact`` also collapses + length-caps.
        return {**identity, "available": False, "reason": redact(str(exc))}
    return {
        **identity,
        "available": True,
        "notebook_limit": limits.notebook_limit,
        "source_limit": limits.source_limit,
        # Subscription tier enum from the same GET_USER_SETTINGS limits block (idx 4);
        # ``None`` on legacy blocks. Opaque key, not an ordinal — see AccountLimits.tier.
        "tier": limits.tier,
        # Global account output language, e.g. "en" / "ja" / "zh_Hans" (``None``
        # when the account has never set one). ``output_language_is_default``
        # disambiguates that ``None``: ``True`` means the account simply uses
        # NotebookLM's default language — NOT a missing/broken value. Envelope-level
        # drift never reaches this branch (``safe_index`` raises → ``available:
        # False`` above); per ADR-0011 drift *at the optional language slot* is by
        # design indistinguishable from unset, so it too surfaces as the default.
        # Read-only here — a setter is tracked in #1723.
        "output_language": output_language,
        "output_language_is_default": output_language is None,
    }


async def _android_info(ctx: Context, *, include_account: bool) -> dict[str, Any]:
    state = get_profile_state(ctx)
    status = None
    if state.storage_path is not None:
        try:
            status = await asyncio.to_thread(
                inspect_master_token_status, state.storage_path, has_env_auth=False
            )
        except (OSError, ValueError):
            pass
    valid = status is not None and status.present and status.unreadable_error_type is None
    account = None
    if include_account:
        account = await _account_block(ctx, authenticated=valid)
    ready = state.client_provider.is_open
    info: dict[str, Any] = {
        "server": SERVER_NAME,
        "version": version_string(),
        "auth": {
            "backend": "android",
            "profile": state.profile,
            "master_token_present": status is not None and status.present,
            "master_token_valid": valid,
            "authenticated": ready and valid,
            "ready": ready,
        },
        "chat_tasks": state.chat_tasks.counts(),
    }
    if include_account:
        info["account"] = account
    return info


async def _web_info(ctx: Context, *, include_account: bool) -> dict[str, Any]:
    """Diagnose the selected Web profile from local files; never return values."""
    state = get_profile_state(ctx)
    web_profiles = state.web_profiles
    if web_profiles is None or state.profile is None:  # pragma: no cover - dispatch guard
        raise RuntimeError("Web profile diagnostics require a configured Web profile")
    health = await web_profiles.health(state.profile)
    # ``session_conflict`` reflects today's files (what a reopen would find); a
    # client already serving owns its session, so it does not veto either field.
    usable = health.local_checks_passed
    account = None
    if include_account:
        account = await _account_block(ctx, authenticated=usable)
    ready = state.client_provider.is_open
    info: dict[str, Any] = {
        "server": SERVER_NAME,
        "version": version_string(),
        "auth": {
            "backend": "web",
            "profile": state.profile,
            "storage_exists": health.storage_exists,
            "json_valid": health.json_valid,
            "cookies_present": health.cookies_present,
            "sid_cookie": health.sid_cookie,
            "master_token_present": health.master_token_present,
            "session_conflict": health.session_conflict,
            "authenticated": ready and usable,
            "ready": ready,
        },
        "chat_tasks": state.chat_tasks.counts(),
    }
    if include_account:
        info["account"] = account
    return info


def register(mcp: Any) -> None:
    """Register the meta tool on ``mcp``."""

    @mcp.tool(annotations=READ_ONLY)
    async def server_info(
        ctx: Context, include_account: SkipValidation[bool] = False
    ) -> dict[str, Any]:
        """Report the server version and local authentication health.

        Returns the package ``version``, live ``chat_tasks`` gauges
        (``{generating, queued, concurrency, cached_results}`` — check load
        before submitting a chat_start batch), and an ``auth`` block (``authenticated`` /
        ``storage_exists`` / ``json_valid`` / ``cookies_present`` / ``sid_cookie`` /
        ``profile``). Use it to confirm the server is logged in before driving
        notebook tools; if ``authenticated`` is false, run ``notebooklm login`` on
        the server host.

        Set ``include_account=True`` to also fetch an ``account`` block: the
        signed-in identity ``{email, authuser}`` (persisted first, then a live
        ``WIZ_global_data`` probe when authenticated; ``None`` only when it can't be
        discovered) plus quota fields ``{available, notebook_limit,
        source_limit, tier, output_language, output_language_is_default}``
        (``output_language`` is the global account code, e.g. ``"en"``, or ``None``
        with ``output_language_is_default: true`` when using NotebookLM's default).
        The quota fields need a *live* session, so the block is off by default — the
        default call is a fast, network-free probe. When the session is missing or
        stale the fields degrade to ``{available: False, reason: ...}`` (identity
        still included) rather than failing the whole call.

        ``profile`` names the resolved storage profile the probe ran against
        (e.g. ``"default"``); the booleans are the actual health signals.

        The absolute on-disk storage path is deliberately **not** returned: it
        leaks the server-host OS username / filesystem layout to any (possibly
        remote) caller, while telling the agent nothing it can act on.
        """
        with mcp_errors():
            # Keep the boolean schema and check the raw value here so FastMCP
            # cannot coerce it before we can return our VALIDATION error.
            if not isinstance(include_account, bool):
                raise ValidationError("include_account must be a boolean")
            state = get_profile_state(ctx)
            if state.web_profiles is not None:
                if include_account:
                    # Open (or join the warm-up) before the file probe so it
                    # describes a session this open minted; a failure is then
                    # reported by the account block.
                    with contextlib.suppress(Exception):
                        await get_client(ctx)
                return await _web_info(ctx, include_account=include_account)
            if state.storage_path is not None:
                return await _android_info(ctx, include_account=include_account)
            # Report the *resolved* profile (never ``None``): this names the
            # profile the auth probe actually ran against (#1790, #1791).
            profile = resolve_profile()
            storage_path = get_storage_path(profile)
            plan = AuthCheckPlan(
                storage_path=storage_path,
                profile=profile,
                has_env_auth=False,
                has_home_env=False,
                auth_source_label=f"file ({storage_path})",
                test_fetch=False,
            )
            result = await run_auth_check(plan, read_env_auth_json=_no_env_auth_json)
            info: dict[str, Any] = {
                "server": SERVER_NAME,
                "version": version_string(),
                "auth": {
                    "authenticated": result.all_passed,
                    "storage_exists": bool(result.checks.get("storage_exists")),
                    "json_valid": bool(result.checks.get("json_valid")),
                    "cookies_present": bool(result.checks.get("cookies_present")),
                    "sid_cookie": bool(result.checks.get("sid_cookie")),
                    "profile": profile,
                },
                # Live detached-ask gauges (chat_start/chat_status): lets an agent
                # see current load before submitting a batch — {generating, queued,
                # concurrency, cached_results}.
                "chat_tasks": get_chat_tasks(ctx).counts(),
            }
            if include_account:
                info["account"] = await _account_block(ctx, authenticated=result.all_passed)
            return info
