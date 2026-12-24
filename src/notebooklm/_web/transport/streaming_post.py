"""Low-level streaming POST helper for the concrete transport kernel."""

from __future__ import annotations

__all__ = [
    "MAX_RPC_RESPONSE_BYTES",
    "stream_post_with_size_cap",
]

import json
from typing import Any

import httpx

from ...exceptions import RPCResponseTooLargeError
from .request_types import PostBody

# Upper bound on a single RPC response body. The streaming POST path enforces
# this with a running size guard so a runaway or hostile server can't exhaust
# process memory by emitting a huge body. 50 MiB is far above any legitimate
# batchexecute response we've observed and well below the OOM threshold on a
# typical workstation. Kept in this module (not ``_runtime/config.py``) so the
# streaming read loop can read it without creating an import cycle through the
# session layer.
MAX_RPC_RESPONSE_BYTES = 50 * 1024 * 1024

# Headers that must NOT survive onto a Response rebuilt from already-decoded
# body bytes. ``content-encoding`` would make ``httpx.Response.__init__``
# re-run the gzip/brotli/zstd decoder on bytes that ``aiter_bytes()`` already
# decoded once, raising ``DecodingError: Error -3 ... incorrect header check``.
# ``content-length`` advertises the compressed size from the wire and no
# longer matches the decoded buffer we hand to the rebuilt Response. Compared
# against ``key.lower()`` so case variants from the wire all match.
_STRIP_HEADERS_ON_REBUFFER = frozenset({"content-encoding", "content-length"})

# Anti-XSSI prefix emitted by Web RPC / GenerateFreeFormStreamed responses.
_ANTI_XSSI_PREFIX = b")]}'"


def _split_anti_xssi_prefix(data: bytes) -> tuple[bytes, bytes] | None:
    """Split leading ``)]}'`` anti-XSSI line from the body, or return ``None``."""
    if not data.startswith(_ANTI_XSSI_PREFIX):
        return None
    newline_idx = data.find(b"\n", len(_ANTI_XSSI_PREFIX))
    if newline_idx == -1:
        return None
    # Verify only optional CR precedes the newline.
    between = data[len(_ANTI_XSSI_PREFIX) : newline_idx]
    if between not in (b"", b"\r"):
        return None
    split_at = newline_idx + 1
    return data[:split_at], data[split_at:]


def _compact_cumulative_chat_frames(buffer: bytearray) -> bytearray | None:
    """Drop superseded cumulative Web chat stream frames while preserving winners.

    NotebookLM's ``GenerateFreeFormStreamed`` endpoint resends the full answer so
    far on every frame, so long answers grow quadratically with answer length and
    can exceed ``max_bytes`` even when the final frame is small. This helper runs
    only when the running buffer exceeds ``max_bytes``.

    Returns a compacted ``bytearray`` if the buffer is a ``GenerateFreeFormStreamed``
    frame stream (``wrb.fr`` envelopes with ``item[1] is None``) and at least one
    complete superseded frame can be dropped. Returns ``None`` for non-chat
    streams (plain bodies or regular ``batchexecute`` RPCs with a string RPC id
    at ``item[1]``) so callers keep strict size-cap rejection intact.

    Frame selection mirrors :func:`parse_streaming_chat_response` so keeping the
    winning frame bytes in original order preserves the final answer, references,
    document, ``isFinalResponse``, ``turn_key``, ``next_steps``,
    ``empty_answer_reason``, drift signals, and any error/terminal frames.
    """
    split = _split_anti_xssi_prefix(bytes(buffer))
    if split is None:
        return None
    prefix, body = split

    # Parse only complete newline-terminated lines; preserve any trailing partial
    # frame verbatim so chunk boundaries inside a frame are never corrupted.
    last_nl = body.rfind(b"\n")
    if last_nl == -1:
        return None
    complete_bytes = body[: last_nl + 1]
    tail = body[last_nl + 1 :]
    lines = complete_bytes.split(b"\n")
    # Remove the empty element created by the trailing newline.
    lines.pop()

    frames: list[tuple[bytes, bytes]] = []
    i = 0
    while i < len(lines):
        raw_line = lines[i]
        stripped = raw_line.strip()
        if not stripped:
            i += 1
            continue
        if stripped.isdigit():
            if i + 1 >= len(lines):
                # Incomplete length-prefixed frame: move it back into tail.
                tail = b"\n".join(lines[i:]) + b"\n" + tail
                break
            payload_line = lines[i + 1]
            frame_bytes = b"\n" + raw_line + b"\n" + payload_line + b"\n"
            frames.append((frame_bytes, payload_line))
            i += 2
        else:
            frame_bytes = raw_line + b"\n"
            frames.append((frame_bytes, stripped))
            i += 1

    if len(frames) < 2:
        return None

    saw_chat_wrb_fr = False
    keep_indices: set[int] = set()
    final_marked_idx: int | None = None
    best_marked_idx: int | None = None
    best_marked_len = -1
    best_unmarked_idx: int | None = None
    best_unmarked_len = -1
    last_final_idx: int | None = None
    last_turn_key_idx: int | None = None
    last_next_steps_idx: int | None = None
    last_empty_reason_idx: int | None = None
    first_parseable_idx: int | None = None
    first_drift_idx: int | None = None

    for idx, (_frame_bytes, payload_line) in enumerate(frames):
        try:
            data = json.loads(payload_line)
        except (ValueError, UnicodeDecodeError):
            keep_indices.add(idx)
            continue
        if not isinstance(data, list) or not data:
            keep_indices.add(idx)
            continue

        frame_must_keep = False
        frame_parseable = False
        frame_is_final = False
        frame_final_marked = False
        frame_marked_len = -1
        frame_unmarked_len = -1
        frame_has_turn_key = False
        frame_has_next_steps = False
        frame_has_empty_reason = False
        frame_has_drift = False

        for item in data:
            if not isinstance(item, list) or len(item) < 2:
                frame_must_keep = True
                continue
            tag = item[0]
            if tag != "wrb.fr":
                # Keep non-wrb.fr frames (e.g., "er", "e", bookkeeping) verbatim.
                frame_must_keep = True
                continue
            if len(item) < 3 or item[1] is not None:
                # Regular batchexecute RPCs carry a string RPC id at item[1].
                # Never compact those — abort and preserve strict size-cap error.
                return None
            inner_json = item[2]
            if not isinstance(inner_json, str):
                # Null inner_json carries rejection/error payload at item[5].
                frame_must_keep = True
                continue
            try:
                inner = json.loads(inner_json)
            except ValueError:
                frame_must_keep = True
                continue

            saw_chat_wrb_fr = True
            frame_parseable = True
            if not isinstance(inner, list):
                continue

            env_is_final = len(inner) > 4 and inner[4] is True
            if env_is_final:
                frame_is_final = True
            if (
                len(inner) > 5
                and isinstance(inner[5], list)
                and inner[5]
                and isinstance(inner[5][0], list)
                and inner[5][0]
            ):
                frame_has_next_steps = True

            if not inner or not isinstance(inner[0], list):
                continue
            row = inner[0]
            text = row[0] if row and isinstance(row[0], str) else ""
            if (
                len(row) > 2
                and isinstance(row[2], list)
                and row[2]
                and isinstance(row[2][0], str)
                and row[2][0]
            ):
                frame_has_turn_key = True
            if len(row) > 3 and row[3] is not None:
                frame_has_empty_reason = True

            type_block = row[4] if len(row) > 4 and isinstance(row[4], list) else None
            is_answer = type_block is not None and len(type_block) > 4 and type_block[4] == 1
            if text:
                if is_answer:
                    if env_is_final:
                        frame_final_marked = True
                    if len(text) > frame_marked_len:
                        frame_marked_len = len(text)
                elif len(text) > frame_unmarked_len:
                    frame_unmarked_len = len(text)
            elif not is_answer and ((len(row) > 4 and row[4] is not None) or len(row) <= 3):
                frame_has_drift = True

        if frame_must_keep:
            keep_indices.add(idx)
            continue

        if frame_parseable and first_parseable_idx is None:
            first_parseable_idx = idx
        if frame_is_final:
            last_final_idx = idx
        if frame_final_marked:
            final_marked_idx = idx
        if frame_marked_len > best_marked_len:
            best_marked_len = frame_marked_len
            best_marked_idx = idx
        if frame_unmarked_len > best_unmarked_len:
            best_unmarked_len = frame_unmarked_len
            best_unmarked_idx = idx
        if frame_has_turn_key:
            last_turn_key_idx = idx
        if frame_has_next_steps:
            last_next_steps_idx = idx
        if frame_has_empty_reason:
            last_empty_reason_idx = idx
        if frame_has_drift and first_drift_idx is None:
            first_drift_idx = idx

    if not saw_chat_wrb_fr:
        return None

    for winner in (
        final_marked_idx,
        best_marked_idx,
        best_unmarked_idx,
        last_final_idx,
        last_turn_key_idx,
        last_next_steps_idx,
        last_empty_reason_idx,
        first_parseable_idx,
        first_drift_idx,
    ):
        if winner is not None:
            keep_indices.add(winner)

    if len(keep_indices) >= len(frames):
        return None

    compacted = bytearray(prefix)
    for idx in sorted(keep_indices):
        compacted.extend(frames[idx][0])
    compacted.extend(tail)
    return compacted


async def stream_post_with_size_cap(
    client: httpx.AsyncClient,
    url: str,
    *,
    body: PostBody,
    headers: dict[str, str] | None,
    timeout: httpx.Timeout | float | None = None,
    max_bytes: int | None = None,
) -> httpx.Response:
    """Issue a streaming POST and buffer the body with a running size guard.

    Uses :meth:`httpx.AsyncClient.stream` so the body is read chunk-by-chunk and
    aborted as soon as the running total exceeds ``max_bytes``. The buffered
    bytes are then attached to a fresh :class:`httpx.Response` with the same
    status code, headers, and request, so downstream callers can keep using
    ``response.text`` / ``response.content`` exactly as they did when this was a
    plain ``client.post`` call.

    Error semantics are preserved verbatim: ``response.raise_for_status()`` is
    invoked while still inside the streaming context so chain middlewares and
    the terminal error mapper see the same :class:`httpx.HTTPStatusError`, with
    ``exc.response.headers`` intact (the response headers arrive before any body
    chunk, so reading them does not require consuming the stream).

    For cumulative Web chat streams (``GenerateFreeFormStreamed``), when the
    buffered bytes cross ``max_bytes``, superseded intermediate frames are
    dropped before enforcing the cap so long answers whose final frame fits
    within ``max_bytes`` succeed with bounded memory.
    """
    if max_bytes is None:
        max_bytes = MAX_RPC_RESPONSE_BYTES

    stream_kwargs: dict[str, Any] = {"content": body}
    if headers:
        stream_kwargs["headers"] = headers
    if timeout is not None:
        stream_kwargs["timeout"] = timeout
    async with client.stream("POST", url, **stream_kwargs) as response:
        response.raise_for_status()
        buffer = bytearray()
        total_bytes_read = 0
        async for chunk in response.aiter_bytes():
            buffer.extend(chunk)
            total_bytes_read += len(chunk)
            if len(buffer) > max_bytes:
                compacted = _compact_cumulative_chat_frames(buffer)
                if compacted is not None:
                    buffer = compacted
                if len(buffer) > max_bytes:
                    raise RPCResponseTooLargeError(
                        f"RPC response exceeded {max_bytes} bytes "
                        f"(read {total_bytes_read} bytes before aborting)",
                        limit_bytes=max_bytes,
                        bytes_read=total_bytes_read,
                    )
        # Reconstruct a fully-buffered Response so downstream consumers
        # (``_web/transport/executor.py`` decode path) can use ``.text`` / ``.content``
        # without dealing with stream state. The request handle is carried
        # over so log/repr surfaces still point at the originating request.
        #
        # ``response.aiter_bytes()`` above yields already-decoded body chunks,
        # so the buffered payload is plain bytes. Filter out
        # ``content-encoding`` (and the now-mismatched ``content-length``) via
        # a dict comprehension — ``httpx.Headers`` inherits from
        # :class:`collections.abc.Mapping`, NOT ``MutableMapping``, so we
        # avoid relying on ``.pop()`` (which is not part of the documented
        # contract and could change across the ``>=0.27,<0.29`` httpx pin).
        # ``httpx.Response(headers=...)`` accepts a plain ``dict`` of
        # ``str -> str`` so this is the documented input shape.
        rebuilt_headers = {
            k: v for k, v in response.headers.items() if k.lower() not in _STRIP_HEADERS_ON_REBUFFER
        }
        return httpx.Response(
            status_code=response.status_code,
            headers=rebuilt_headers,
            content=bytes(buffer),
            request=response.request,
        )
