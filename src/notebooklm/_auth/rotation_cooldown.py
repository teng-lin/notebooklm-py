"""Share RotateCookies refusals across processes using the same profile."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from .._atomic_io import atomic_write_json
from .cookie_policy import _AUTH_MATERIAL_COOKIE_NAMES
from .cookie_types import _cookie_header_names
from .mint_service import KEEPALIVE_ROTATE_URL
from .paths import canonical_storage_key

_COOLDOWN_SECONDS = 1800
_ROTATION_COOKIE_NAMES = _AUTH_MATERIAL_COOKIE_NAMES | {"__Secure-1PSID", "__Secure-3PSID"}


@dataclass(frozen=True)
class RotationCooldown:
    marker: Path
    fingerprint: str = field(repr=False)

    @classmethod
    def for_session(
        cls, storage_path: Path | None, cookies: httpx.Cookies
    ) -> RotationCooldown | None:
        try:
            path = canonical_storage_key(storage_path)
        except (OSError, RuntimeError):
            return None
        if path is None:
            return None
        rotation_cookies = httpx.Cookies()
        for cookie in cookies.jar:
            if cookie.name in _ROTATION_COOKIE_NAMES and cookie.value:
                rotation_cookies.jar.set_cookie(cookie)
        request = httpx.Request("GET", KEEPALIVE_ROTATE_URL)
        try:
            rotation_cookies.set_cookie_header(request)
        except ValueError:
            return None
        cookie_header = request.headers.get("cookie", "")
        if "SID" not in _cookie_header_names(cookie_header):
            return None
        fingerprint = hashlib.sha256(cookie_header.encode()).hexdigest()
        return cls(path.with_name(f".{path.name}.rotate-denied"), fingerprint)

    def active(self) -> bool:
        try:
            age = time.time() - self.marker.stat().st_mtime
            return (
                0 <= age < _COOLDOWN_SECONDS
                and json.loads(self.marker.read_text(encoding="utf-8")) == self.fingerprint
            )
        except (OSError, ValueError):
            return False

    def record_refusal(self, exc: httpx.HTTPError) -> None:
        if not isinstance(exc, httpx.HTTPStatusError) or exc.response.status_code != 401:
            return
        try:
            atomic_write_json(self.marker, self.fingerprint)
        except OSError:
            # Cache failures leave the ordinary in-process rotation throttle in effect.
            pass
