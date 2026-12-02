import json
import os
import time
from pathlib import Path

import httpx
import pytest
from pytest_httpx import HTTPXMock

from notebooklm._auth import keepalive, psidts_recovery
from notebooklm._auth.refresh import fetch_tokens_with_domains
from notebooklm._auth.rotation_cooldown import RotationCooldown
from notebooklm.config import get_base_url
from notebooklm.exceptions import AuthError


def _status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", keepalive.KEEPALIVE_ROTATE_URL)
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError("synthetic issuer rejection", request=request, response=response)


def _profile_with_sid(storage_path: Path) -> httpx.Cookies:
    rows = [
        {"name": name, "value": f"synthetic-{name}", "domain": ".google.com", "path": "/"}
        for name in ("SID", "APISID", "SAPISID", "LSID")
    ]
    storage_path.write_text(json.dumps({"cookies": rows}))
    jar = httpx.Cookies()
    for row in rows:
        jar.set(row["name"], row["value"], domain=row["domain"], path=row["path"])
    return jar


def test_profile_alias_uses_the_same_marker(tmp_path: Path) -> None:
    path = tmp_path / "storage_state.json"
    jar = _profile_with_sid(path)
    alias = tmp_path / "linked-state.json"
    try:
        alias.symlink_to(path)
    except OSError:
        pytest.skip("creating symlinks requires permission on this platform")

    cooldown = RotationCooldown.for_session(path, jar)
    assert cooldown is not None
    cooldown.record_refusal(_status_error(401))

    aliased_cooldown = RotationCooldown.for_session(alias, jar)
    assert aliased_cooldown == cooldown
    assert aliased_cooldown.active()

    jar.set("SID", "synthetic-app-host-session", domain="notebook.google.com")
    assert RotationCooldown.for_session(path, jar) == cooldown
    jar.set("__Secure-1PSIDTS", "synthetic-freshness", domain=".google.com")
    assert RotationCooldown.for_session(path, jar) != cooldown


@pytest.mark.no_default_keepalive_mock
@pytest.mark.parametrize("method", ["inline", "keepalive"])
async def test_http_401_records_cooldown_for_the_attempted_sid(
    tmp_path: Path, httpx_mock: HTTPXMock, method: str
) -> None:
    path = tmp_path / "storage_state.json"
    jar = _profile_with_sid(path)
    cooldown = RotationCooldown.for_session(path, jar)
    assert cooldown is not None
    httpx_mock.add_response(method="POST", url=keepalive.KEEPALIVE_ROTATE_URL, status_code=401)

    if method == "inline":
        assert not psidts_recovery._recover_psidts_inline(path)
    else:
        async with httpx.AsyncClient(cookies=jar) as client:
            await keepalive._rotate_cookies(client, path)

    assert cooldown.active()
    assert "synthetic-SID" not in cooldown.marker.read_text(encoding="utf-8")


@pytest.mark.no_default_keepalive_mock
async def test_saved_refusal_skips_both_paths_but_does_not_block_new_sid(
    tmp_path: Path, httpx_mock: HTTPXMock
) -> None:
    path = tmp_path / "storage_state.json"
    jar = _profile_with_sid(path)
    cooldown = RotationCooldown.for_session(path, jar)
    assert cooldown is not None
    cooldown.record_refusal(_status_error(429))
    assert not cooldown.marker.exists()
    cooldown.record_refusal(_status_error(401))
    assert cooldown.active()

    assert not psidts_recovery._recover_psidts_inline(path)
    async with httpx.AsyncClient(cookies=jar) as client:
        await keepalive._rotate_cookies(client, path)
    assert httpx_mock.get_requests() == []

    httpx_mock.add_response(
        method="GET",
        url=f"{get_base_url()}/",
        text='{"SNlM0e":"synthetic-csrf","FdrFJe":"synthetic-session"}',
    )
    assert await fetch_tokens_with_domains(path) == ("synthetic-csrf", "synthetic-session")
    assert [request.method for request in httpx_mock.get_requests()] == ["GET"]

    jar.set("SID", "synthetic-new-session", domain=".google.com")
    new_session = RotationCooldown.for_session(path, jar)
    assert new_session is not None
    assert not new_session.active()

    expired = time.time() - 3600
    os.utime(cooldown.marker, (expired, expired))
    assert not cooldown.active()


@pytest.mark.no_default_keepalive_mock
async def test_expired_session_still_reports_relogin_during_cooldown(
    tmp_path: Path, httpx_mock: HTTPXMock
) -> None:
    path = tmp_path / "storage_state.json"
    jar = _profile_with_sid(path)
    cooldown = RotationCooldown.for_session(path, jar)
    assert cooldown is not None
    cooldown.record_refusal(_status_error(401))

    sign_in = "https://accounts.google.com/v3/signin/identifier"
    httpx_mock.add_response(
        method="GET", url=f"{get_base_url()}/", status_code=302, headers={"Location": sign_in}
    )
    httpx_mock.add_response(method="GET", url=sign_in, text="<html/>")

    with pytest.raises(AuthError, match="notebooklm login"):
        await fetch_tokens_with_domains(path)
    assert [request.method for request in httpx_mock.get_requests()] == ["GET", "GET"]
