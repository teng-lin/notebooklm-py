"""File-transfer helpers for the source MCP tools.

Split out of :mod:`.sources` to keep that module under the ADR-0008 size budget:
this is the file-specific slice of ``source_add`` (incl. its ``bytes_base64`` mode) — the
signed-URL broker (:func:`_broker_upload`), the in-channel base64 decode
(:func:`_decode_upload_b64`) + byte-spool (:func:`_add_bytes`), and the shared
plan-build/execute seam (:func:`_add_one`) they and the URL/text/batch paths reuse.

Imports NO ``click`` / ``rich`` / ``cli``.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import math
import mimetypes
import os
import shutil
import tempfile
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastmcp import Context

from ..._app import source_add as add_core
from ...exceptions import ValidationError
from .._confirm import READ_ONLY
from .._context import get_file_transfer
from .._errors import mcp_errors
from .._filelink import UPLOAD_TTL, FileLinkError, FileTransferConfig
from .._hostupload import spool_host_upload

if TYPE_CHECKING:
    from ...client import NotebookLMClient
    from ...types import Source

#: Operator-configured directories that stdio ``source_add(source_type="file",
#: path=...)`` may read. OS pathsep-separated; unset/empty → host-path file-add
#: is off. ``$HOME`` and ``~/.notebooklm`` are rejected as roots.
ALLOWED_ROOTS_ENV = "NOTEBOOKLM_MCP_ALLOWED_ROOTS"

#: Cap on ``source_add``'s ``bytes_base64`` payload — measured on the base64 STRING
#: (what rides in the MCP message), NOT the decoded size. 10,000 chars ≈ 7.3 KiB of
#: real file (base64 inflates ~4/3). Chosen so the whole ``tools/call`` request
#: (~1.36× the file, envelope included) stays well under the ~13–16 KiB argument
#: ceiling MCP clients enforce before transit (claude-code#55923); a bigger file
#: must take the signed-URL flow (``source_add(source_type="file")`` →
#: ``upload_required``), which caps at 200 MiB.
_MAX_UPLOAD_B64_CHARS = 10_000


def _upload_too_large(n_chars: int) -> ValidationError:
    """Build the over-cap rejection, naming the signed-URL fallback to take instead."""
    return ValidationError(
        f"bytes_base64 is {n_chars} chars; the in-channel cap is {_MAX_UPLOAD_B64_CHARS} "
        "(~7 KB of file). For a larger file call source_add(source_type='file') to get "
        "an upload_required signed URL."
    )


def _decode_upload_b64(bytes_base64: str) -> bytes:
    """Validate + decode a base64 upload payload from the MCP channel.

    Fail-fast, whitespace-tolerant, then strict — in that order:

    * a fast length pre-check rejects a grossly oversized payload BEFORE the O(n)
      whitespace strip allocates. The ~10% headroom tolerates line-wrapping
      whitespace (76-col base64 adds ~1.3% newlines) without over-allocating;
    * whitespace is stripped so wrapped / MIME base64 decodes, then the CLEANED
      length is checked against the cap — so wrapping can neither smuggle bytes
      past the cap NOR get a valid near-cap payload rejected for its newlines;
    * ``validate=True`` rejects non-alphabet garbage; an empty decode is rejected.

    The cap is on the base64 STRING (what rides in the MCP message), not the decoded
    byte count — see :data:`_MAX_UPLOAD_B64_CHARS`. Raises :class:`ValidationError`.
    """
    if len(bytes_base64) > _MAX_UPLOAD_B64_CHARS + _MAX_UPLOAD_B64_CHARS // 10:
        raise _upload_too_large(len(bytes_base64))
    cleaned = "".join(bytes_base64.split())
    if len(cleaned) > _MAX_UPLOAD_B64_CHARS:
        raise _upload_too_large(len(cleaned))
    try:
        raw = base64.b64decode(cleaned, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValidationError("bytes_base64 is not valid base64") from exc
    if not raw:
        raise ValidationError("bytes_base64 decoded to no bytes (empty file)")
    return raw


def _broker_upload(
    cfg: FileTransferConfig,
    notebook_id: str,
    *,
    title: str | None,
    mime_type: str | None,
    path: str | None,
) -> dict[str, Any]:
    """Mint a signed upload URL for a remote ``source_add type=file``.

    The agent-supplied ``title`` / ``mime_type`` ride in the signed token (so they
    survive the browser round-trip and cannot be tampered with). When ``title`` is
    unset, the supplied ``path``'s basename seeds the default. The signer injects
    expiry; ``expires_at`` mirrors the upload TTL for the caller.

    Returns the ``upload_required`` payload (#1801): two first-class actor paths —
    ``human_upload`` (browser/mobile) and ``agent_upload`` (raw-body POST) — plus an
    ``agent_instructions`` try-then-fallback rule, a ``mime_locked`` flag (true only
    when a mime was signed, so the request ``Content-Type`` is ignored), and
    ``expires_at_iso`` / ``expires_in_seconds`` beside the unix ``expires_at``. The
    top-level ``url`` is retained but deprecated in favor of ``human_upload.url``.
    """
    default_title = title
    if not default_title and path:
        # The agent's path may be Windows-style (``C:\\Users\\me\\report.pdf``) even
        # though this server runs on Linux, where ``os.path.basename`` won't split on
        # ``\\`` — normalize first so the default title is the real leaf.
        default_title = os.path.basename(path.replace("\\", "/")) or None
    payload: dict[str, Any] = {"nb": notebook_id}  # op stamped by upload_url
    if default_title:
        payload["title"] = default_title
    if mime_type:
        payload["mime"] = mime_type
    url = cfg.upload_url(payload)
    token = url.rsplit("/", 1)[1]
    # ``upload_url`` just stamped ``exp = now + UPLOAD_TTL``; compute it directly rather than
    # a full ``verify()`` (HMAC + base64 + JSON) purely to read one field back. Drift is ≤1s
    # on a 15-min TTL — immaterial to expires_at / _iso and the short-link store window.
    expires_at = int(time.time()) + UPLOAD_TTL
    # Tap-friendly short link over the SAME token: the human path gets ``/u/<shortid>``
    # (survives mobile-chat corruption of the long token — live-confirmed), the agent path
    # keeps the direct ``/files/ul`` URL (a ``/u/`` id only serves GET→redirect, not the raw
    # POST). await_upload accepts either.
    short_url = f"{cfg.base_url.rstrip('/')}/u/{cfg.short_links.put(token, expires_at)}"
    expires_iso = (
        datetime.fromtimestamp(expires_at, tz=timezone.utc).isoformat().replace("+00:00", "Z")
    )
    approx_minutes = UPLOAD_TTL // 60
    # The signed token's mime wins server-side; a request Content-Type is honored
    # ONLY when no mime was signed (see _fileroutes upload_route). So expose
    # Content-Type as an agent knob only in the unlocked case, and flag the locked
    # case with ``mime_locked`` instead of the old confusing header prose. Mirror the
    # exact truthiness that gates signing ``mime`` above (``if mime_type``) so the
    # flag can't claim locked while the token carried no mime (e.g. mime_type == "").
    mime_locked = bool(mime_type)
    agent_headers: dict[str, str] = {"Accept": "application/json"}
    # When unlocked, the request Content-Type is the ONLY mime signal (no
    # extension sniffing server-side), so the example must set it too — an agent
    # is as likely to copy the curl example as to read ``headers``.
    example_ct = "" if mime_locked else '-H "Content-Type: application/pdf" '
    if not mime_locked:
        agent_headers["Content-Type"] = "<mime-type of the file, e.g. application/pdf>"
    return {
        "status": "upload_required",
        "notebook_id": notebook_id,
        # DEPRECATED (kept for backward compat): use human_upload.url instead.
        "url": url,
        "expires_at": expires_at,
        "expires_at_iso": expires_iso,
        # Nominal TTL at mint time — expires_at / expires_at_iso are the authoritative deadline.
        "expires_in_seconds": UPLOAD_TTL,
        "mime_locked": mime_locked,
        # Human/browser path, first-class so an agent that cannot upload the bytes
        # itself reliably surfaces the link to the user (the mobile case). Uses the SHORT
        # ``/u/<shortid>`` link — a long opaque token gets mangled in a mobile chat.
        "human_upload": {
            "url": short_url,
            "instructions": (
                "Open this link in a browser on the device that has the file, then "
                "pick the file to upload. Works on mobile (photo library / Files). "
                f"Link expires in ~{approx_minutes} min."
            ),
        },
        # An agent holding the bytes skips the browser: POST them as the raw body here.
        "agent_upload": {
            "method": "POST",
            "url": f"{url}?filename=<basename>",
            "headers": agent_headers,
            "body": "the raw file bytes (not multipart/form-data)",
            "returns": '{"status": "added", "source_id": ...}',
            "example": (
                f'curl -X POST -H "Accept: application/json" {example_ct}'
                f'--data-binary @report.pdf "{url}?filename=report.pdf"'
            ),
        },
        # One authoritative rule instead of asking the agent to predict its own
        # environment: attempt the machine path, fall back to the human path.
        "agent_instructions": (
            "If you hold the file bytes, try agent_upload first (POST the raw bytes). "
            "If that fails with a network/egress error, surface human_upload.url to "
            "the user and ask them to open it in a browser and upload the file."
        ),
    }


#: MIME types too generic to seed a useful extension. ``application/octet-stream`` is
#: "unknown binary"; ``guess_extension`` maps it to a platform-dependent suffix
#: (``.bin`` / ``.so`` / ``.obj`` / …), none better than the extensionless-equivalent
#: NotebookLM already rejects — and all of which would wrongly clobber a real extension
#: the title carries (``notes.txt`` → ``notes.txt.bin``, #1955 review). Treat them as
#: "no extension signal" so a title's own extension wins instead.
_GENERIC_MIMES = frozenset({"application/octet-stream", "binary/octet-stream"})


def _seed_upload_filename(
    filename: str | None, title: str | None, mime_type: str | None
) -> str | None:
    """Pick the spool basename for a bytes upload so a real extension survives to disk.

    NotebookLM 400s an extensionless upload (#1955), yet the folded ``source_add``
    bytes path let ``title`` / ``mime_type`` ride along without either seeding the
    basename — a caller passing ``bytes_base64 + title`` (no ``filename``) landed on
    ``upload.bin`` and hit the 400 even for plain text. Priority:

    * an explicit ``filename`` wins verbatim (unchanged behavior);
    * otherwise seed the stem from ``title`` (default ``"upload"``) and the extension
      from a *specific* ``mime_type`` via :func:`mimetypes.guess_extension`
      (``text/plain`` → ``.txt``, ``application/pdf`` → ``.pdf``), not doubling one the
      title already spells (``report.pdf`` + ``.pdf`` → ``report.pdf``);
    * a generic ``application/octet-stream`` carries no real extension signal
      (:data:`_GENERIC_MIMES`), so it never overrides an extension the title already
      has (``notes.txt`` stays ``notes.txt``, not ``notes.txt.bin``);
    * with no usable mime extension, a title that already carries one seeds the name;
    * failing all of that, return ``None`` so :func:`safe_upload_name` applies its
      extensioned ``upload.bin`` fallback rather than a bare extensionless name.

    The result is ALWAYS passed through :func:`safe_upload_name` for the security pass
    (path-traversal / control-char / byte-length defenses) — this only chooses a better
    *candidate*, never bypasses sanitization.
    """
    if filename:
        return filename
    stem = (title or "").strip()
    # guess_extension does an exact (lower-cased) dict lookup, so a parameterized
    # Content-Type like ``text/plain; charset=utf-8`` — a standard value an HTTP-facing
    # connector passes — would miss and reproduce #1955. Strip params to the bare type
    # first, the same normalization the sibling ``/files/ul`` route applies.
    bare_mime = mime_type.split(";", 1)[0].strip().lower() if mime_type else ""
    ext = (
        mimetypes.guess_extension(bare_mime)
        if bare_mime and bare_mime not in _GENERIC_MIMES
        else None
    )
    if ext:
        # Only skips doubling on an exact match, so a title carrying a DIFFERENT
        # extension than a specific mime implies (``report.doc`` + ``application/pdf``
        # → ``report.doc.pdf``) still gets one appended — a known simplification: the
        # upload succeeds either way since a real extension is present.
        if stem and os.path.splitext(stem)[1].lower() == ext.lower():
            return stem
        return (stem or "upload") + ext
    if stem and os.path.splitext(stem)[1]:
        return stem
    return None


@contextmanager
def _spool_stdio_upload(content: str) -> Iterator[Path]:
    """Validate a stdio host-path file-add against operator-configured roots.

    Default-deny: unset ``NOTEBOOKLM_MCP_ALLOWED_ROOTS`` refuses every host
    path. Credential filenames and Playwright profile dirs are refused even
    inside a configured root. Remote HTTP never calls this — it brokers a
    signed URL and does not open ``path``.
    """
    try:
        with spool_host_upload(
            content,
            allowed_roots=add_core.parse_upload_allowed_roots(os.environ.get(ALLOWED_ROOTS_ENV)),
        ) as path:
            yield path
    except add_core.SourceAddValidationError as exc:
        if exc.reason == "upload_root_not_configured":
            raise ValidationError(
                "stdio source_add(source_type='file', path=...) is off until "
                f"{ALLOWED_ROOTS_ENV} is set to one or more upload directories "
                "(not $HOME and not ~/.notebooklm)"
            ) from exc
        if exc.reason == "path_outside_allowed_root":
            raise ValidationError(f"path is outside {ALLOWED_ROOTS_ENV}") from exc
        if exc.reason == "credential_path_disallowed":
            raise ValidationError(
                "refusing to upload a credential or Playwright profile path"
            ) from exc
        raise


async def _add_bytes(
    client: NotebookLMClient,
    notebook_id: str,
    raw: bytes,
    *,
    filename: str | None,
    title: str | None,
    mime_type: str | None,
) -> Source:
    """Spool decoded in-channel bytes to a private temp file, then add it as a file source.

    The neutral add path (:func:`_add_one` → ``build_source_add_plan`` +
    ``execute_source_add``) only accepts a filesystem path, so the bytes are written
    to a ``0600`` file under a ``0700`` ``mkdtemp`` dir — the same spool-then-add
    shape the ``/files/ul`` upload route uses, minus the signed-token / single-use /
    concurrency machinery that guards that PUBLIC internet-facing route (this path is
    already authenticated by the MCP session, so none of it applies). The basename is
    seeded from ``filename`` — or, when it is absent, from ``title`` + a
    ``mime_type``-inferred extension (:func:`_seed_upload_filename`, #1955) so a
    caller who passes only ``bytes_base64 + title`` doesn't 400 on an extensionless
    ``upload.bin`` — and then sanitized to a safe basename (traversal / control-char /
    empty defenses shared with the upload route via ``safe_upload_name``). The temp
    tree is always removed — on success, a rejected add, or an error.
    """
    safe = add_core.safe_upload_name(_seed_upload_filename(filename, title, mime_type))
    temp_dir = tempfile.mkdtemp(prefix="nblm-mcp-ulb-")
    try:
        temp_path = os.path.join(temp_dir, safe)
        fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(raw)
        return await _add_one(
            client,
            notebook_id,
            os.path.realpath(temp_path),
            source_type="file",
            title=title,
            mime_type=mime_type,
            allow_internal=False,
        )
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


async def _add_one(
    client: NotebookLMClient,
    notebook_id: str,
    content: str,
    *,
    source_type: add_core.SourceAddType,
    title: str | None,
    mime_type: str | None,
    allow_internal: bool,
    fallback_fetch: bool = False,
    cleanup_on_failure: bool = False,
    fallback_metadata: dict[str, Any] | None = None,
) -> Source:
    """Build the source-add plan + execute it, returning the created ``Source``.

    The single seam shared by single-mode and batch-mode ``source_add`` (and the
    point #1679 layers add-time failure-signaling onto). Callers do their own
    presence / host validation BEFORE reaching here — single mode via
    ``_select_content`` (which keeps the YouTube-host guard), batch mode via
    the explicit ``source_type="url"`` that forces :func:`add_core.validate_url`.
    File inputs here are private spools: stdio paths are pinned and copied by
    :func:`_spool_stdio_upload` before any await; in-channel bytes are already
    supplied by the caller.
    """
    plan = add_core.build_source_add_plan(
        content=content,
        source_type=source_type,
        title=title,
        mime_type=mime_type,
        follow_symlinks=False,
        validate_path=add_core.validate_upload_path,
        looks_path_shaped=add_core.looks_like_path,
        allow_internal=allow_internal,
    )
    result = await add_core.execute_source_add(
        client,
        add_core.SourceAddExecutionPlan(
            notebook_id=notebook_id,
            plan=plan,
            fallback_fetch=fallback_fetch,
            cleanup_on_failure=cleanup_on_failure,
        ),
    )
    fallback = getattr(result, "fallback", None)
    if fallback is not None and fallback_metadata is not None:
        from ..._app.serialize import to_jsonable

        fallback_metadata.update(to_jsonable(fallback))
    return result.source


#: Default poll window for :func:`_await_upload`. Kept safely under the ~60s
#: connector-timeout watchdog observed on claude.ai's remote MCP transport (which
#: measures time-to-first-response-byte); on timeout the tool returns ``pending`` so
#: the model re-invokes next turn — the re-invoke loop, not any keepalive, is the
#: load-bearing completion mechanism (ADR-0024 / Phase 1). Raise only after a live
#: timing test.
_AWAIT_TIMEOUT_S = 45.0
_AWAIT_POLL_INTERVAL_S = 2.0
#: Hard ceiling on a single ``await_upload`` poll — kept just under the ~60s connector
#: watchdog so the tool always returns a clean ``pending`` (→ re-invoke) before the transport
#: cuts the call. A caller asking for more is clamped, not honored.
_AWAIT_MAX_TIMEOUT_S = 55.0


def _extract_ul_token(token_or_url: str) -> str:
    """Return the bare ``ul`` token from either a raw token or a full
    ``{base}/files/ul/{token}`` URL. Tokens are ``base64url . base64url`` (no ``/``, ``?``
    or ``#``), so trimming at the first of those is safe."""
    text = token_or_url.strip()
    marker = "/files/ul/"
    if marker in text:
        text = text.split(marker, 1)[1]
    for sep in ("?", "#", "/"):
        text = text.split(sep, 1)[0]
    return text


def _resolve_upload_token(cfg: FileTransferConfig, token_or_url: str) -> str | None:
    """Resolve any of the three link shapes ``await_upload`` accepts to the signed token:
    a tap-friendly ``{base}/u/<shortid>`` (looked up in the in-process short-link store), a
    full ``{base}/files/ul/<token>``, or a bare token. Returns ``None`` only for an unknown
    or expired short id (the caller reports it as expired/invalid, same as a bad token)."""
    text = token_or_url.strip()
    if "/u/" in text:
        shortid = text.split("/u/", 1)[1]
        for sep in ("?", "#", "/"):
            shortid = shortid.split(sep, 1)[0]
        return cfg.short_links.get(shortid)
    return _extract_ul_token(text)


async def _await_upload(
    cfg: FileTransferConfig,
    token_or_url: str,
    *,
    timeout_s: float = _AWAIT_TIMEOUT_S,
    poll_interval_s: float = _AWAIT_POLL_INTERVAL_S,
    progress: Callable[[], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    """Poll the in-process completion map for the upload behind ``token_or_url``.

    Returns one of:
    - ``{"status": "received", "source_id": ..., "file": {...}}`` — the browser/agent
      upload committed a source (same process wrote it; ADR-0024).
    - ``{"status": "unconfirmed", "hint": ...}`` — registration or finalization is uncertain;
      reconcile with source_list before minting a new link. Do not retry this token.
    - ``{"status": "pending", "hint": ...}`` — nothing yet after ``timeout_s``; the
      model should re-invoke with the same link.
    - ``{"status": "expired_or_invalid", "hint": ...}`` — the link failed signature/
      expiry/op checks; mint a fresh one via ``source_add(source_type="file")``.

    ``progress`` (best-effort) is awaited at t=0 and each poll tick as a keepalive; the
    design does not depend on it, so its exceptions are swallowed (a missing client
    progressToken or a transient notify error must never abort the wait — the re-invoke
    loop, not the keepalive, is the load-bearing completion path).
    """

    async def _emit_progress() -> None:
        if progress is None:
            return
        try:
            await progress()
        except Exception:  # noqa: BLE001 - best-effort keepalive, never abort the poll
            pass

    invalid = {
        "status": "expired_or_invalid",
        "hint": "this upload link is invalid or expired — call "
        'source_add(source_type="file") to get a fresh one',
    }
    # Bound the poll window: a non-finite timeout would never satisfy the deadline check
    # (an unbounded loop), and one past the ~60s connector watchdog would let the request
    # die instead of returning a clean ``pending`` — breaking the re-invoke loop the design
    # relies on. Clamp to [0, _AWAIT_MAX_TIMEOUT_S]; reject NaN/inf outright.
    if not math.isfinite(timeout_s):
        raise ValidationError("timeout must be a finite number of seconds")
    timeout_s = max(0.0, min(timeout_s, _AWAIT_MAX_TIMEOUT_S))
    token = _resolve_upload_token(cfg, token_or_url)
    if token is None:  # unknown/expired short id
        return invalid
    try:
        payload = cfg.signer.verify(token, op="ul")
    except FileLinkError:
        # The start-token may have expired WHILE a large upload finished — but the
        # ``/files/ul`` POST verified it live and committed a result. Recover that result
        # (MAC + op still enforced via allow_expired) rather than lose a successful add; a
        # truly bad/forged token, or an expired one with nothing committed, stays invalid.
        try:
            expired_payload = cfg.signer.verify(token, op="ul", allow_expired=True)
        except FileLinkError:
            return invalid
        if not cfg.matches_profile(expired_payload):
            return invalid
        done = cfg.jti_store.completed(str(expired_payload.get("jti") or ""))
        if done is not None:
            if done.get("status") == "unconfirmed":
                return done
            return {"status": "received", "source_id": done.get("source_id"), "file": done}
        return invalid
    if not cfg.matches_profile(payload):
        return invalid
    jti = str(payload.get("jti") or "")
    deadline = time.monotonic() + timeout_s
    await _emit_progress()
    while True:
        result = cfg.jti_store.completed(jti)
        if result is not None:
            if result.get("status") == "unconfirmed":
                return result
            return {"status": "received", "source_id": result.get("source_id"), "file": result}
        if time.monotonic() >= deadline:
            return {
                "status": "pending",
                "hint": "upload not detected yet — re-invoke await_upload with the same link",
            }
        # Never sleep past the deadline — cap the tick to the time remaining so a small
        # custom timeout returns ``pending`` on time instead of overshooting by an interval.
        await asyncio.sleep(min(poll_interval_s, max(0.0, deadline - time.monotonic())))
        await _emit_progress()


def register_file_tools(mcp: Any) -> None:
    """Register the file-transfer MCP tools that live in this sibling module.

    Currently just ``await_upload`` (Phase 1). Called from ``tools.sources.register``
    so the sources domain keeps a single manifest entry point while this module holds
    the file-specific overflow (ADR-0008 size budget)."""

    @mcp.tool(
        annotations=READ_ONLY,
        # ChatGPT (Apps SDK) gates component-initiated tool calls behind this opt-in
        # (``openai/widgetAccessible`` defaults to false), so the upload widget's auto-confirm
        # ``window.openai.callTool("await_upload", …)`` is rejected without it (#1891). Harmless
        # on other hosts / when the widget is off — it's a read-only completion poll.
        meta={"openai/widgetAccessible": True},
    )
    async def await_upload(ctx: Context, upload_link: str, timeout: float = 45.0) -> dict[str, Any]:
        """Wait for a file uploaded via a ``source_add(source_type="file")`` link to land.

        Pass the ``human_upload.url`` (or the bare token) that ``source_add`` returned.
        Polls the server in-process until the browser/agent upload commits the source:

        * ``{"status":"received","source_id",...,"file":{...}}`` — the upload landed.
        * ``{"status":"pending",...}`` — nothing yet after ~``timeout`` s; **re-invoke with
          the same link** (the wait resumes; a transport reset does not lose it).
        * ``{"status":"unconfirmed",...}`` — the upload may have landed, but its source
          could not be confirmed. Check ``source_list`` before requesting a new link
          to avoid adding the same file twice.
        * ``{"status":"expired_or_invalid",...}`` — the link failed; mint a fresh one via
          ``source_add(source_type="file")``.
        """
        with mcp_errors():
            cfg = get_file_transfer(ctx)
            if cfg is None:
                raise ValidationError(
                    "await_upload needs the remote signed-URL transport; set "
                    "NOTEBOOKLM_MCP_PUBLIC_URL on the server to enable it"
                )

            # Emit a progress notification each poll tick (t=0 + every ~2s) so an MCP host
            # watching for a stalled call sees liveness across the ~45s wait — the re-invoke
            # loop stays the load-bearing completion path. ``progress`` climbs a plain tick
            # counter (an honest liveness ping, not an upload %-done — this polls, it doesn't
            # transfer the bytes). It's best-effort by ``_await_upload``'s contract (swallowed
            # on error; a no-op when the client sent no progressToken).
            ticks = 0

            async def _keepalive() -> None:
                nonlocal ticks
                ticks += 1
                await ctx.report_progress(progress=ticks, message="waiting for the upload to land…")

            return await _await_upload(cfg, upload_link, timeout_s=timeout, progress=_keepalive)
