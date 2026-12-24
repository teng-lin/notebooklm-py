"""Regression tests for cumulative Web chat stream compaction (#2610)."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager

import httpx
import pytest

from notebooklm._web.rows.chat_stream import parse_streaming_chat_response
from notebooklm._web.transport.streaming_post import stream_post_with_size_cap
from notebooklm.exceptions import RPCResponseTooLargeError


def _make_chat_frame(
    text: str,
    *,
    final: bool = False,
    is_answer: bool = True,
    turn_key: list[object] | None = None,
    next_steps: list[object] | None = None,
    empty_reason: int | None = None,
) -> str:
    type_block: list[object] | None = [[], None, None, [], 1] if is_answer else None
    row: list[object] = [text, None, turn_key or ["conv", 1], empty_reason, type_block]
    envelope: list[object] = [row, None, None, None, final]
    if next_steps is not None:
        envelope.append([next_steps])
    data = json.dumps([["wrb.fr", None, json.dumps(envelope)]])
    return f"\n{len(data)}\n{data}"


def _make_client_with_chunks(chunks: list[bytes]) -> httpx.AsyncClient:
    class _FakeResponse:
        status_code = 200
        headers: dict[str, str] = {}
        request = httpx.Request("POST", "https://example.test")

        def raise_for_status(self) -> None:
            return None

        async def aiter_bytes(self):
            for chunk in chunks:
                yield chunk

    @asynccontextmanager
    async def fake_stream(method, url, **kwargs):
        yield _FakeResponse()

    client = httpx.AsyncClient()
    client.stream = fake_stream  # type: ignore[method-assign]
    return client


@pytest.mark.asyncio
async def test_cumulative_chat_stream_exceeding_cap_compacts_and_preserves_final_answer():
    """Exact #2610 scenario: 39 MiB cumulative stream under a 4 MiB cap succeeds."""
    words = [f"word{i}" for i in range(6000)]
    frames = [_make_chat_frame(" ".join(words[:n]), final=(n == 6000)) for n in range(4, 6001, 4)]
    body = (")]}'\n" + "".join(frames) + "\n").encode()
    cap = 4 * 1024 * 1024
    assert len(body) > cap

    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    async with httpx.AsyncClient(transport=transport) as client:
        response = await stream_post_with_size_cap(
            client,
            "https://example.test",
            body=b"",
            headers=None,
            max_bytes=cap,
        )

    assert len(response.content) <= cap
    parsed = parse_streaming_chat_response(response.text)
    assert parsed.answer == " ".join(words)
    assert parsed.turn_key is not None
    assert parsed.turn_key.session_id == "conv"


@pytest.mark.asyncio
async def test_chunked_stream_mid_frame_compacts_safely():
    """Arbitrary chunk boundaries splitting frames still compact cleanly."""
    parts = [f"chunk_{i}_" + ("a" * 300) for i in range(1, 25)]
    frames = [
        _make_chat_frame(
            " ".join(parts[:i]),
            final=(i == len(parts)),
            turn_key=["session-abc", "turn-1", 1],
            next_steps=[["Follow-up question?", 1]] if i == 3 else None,
        )
        for i in range(1, len(parts) + 1)
    ]
    body = (")]}'\n" + "".join(frames) + "\n").encode()
    cap = 16 * 1024
    assert len(body) > cap

    chunk_size = 1009  # Prime size to split across frame/header boundaries.
    chunks = [body[i : i + chunk_size] for i in range(0, len(body), chunk_size)]
    client = _make_client_with_chunks(chunks)
    try:
        response = await stream_post_with_size_cap(
            client,
            "https://example.test",
            body=b"",
            headers=None,
            max_bytes=cap,
        )
    finally:
        await client.aclose()

    assert len(response.content) <= cap
    parsed = parse_streaming_chat_response(response.text)
    assert parsed.answer == " ".join(parts)
    assert parsed.turn_key is not None
    assert parsed.turn_key.session_id == "session-abc"
    assert len(parsed.next_steps) == 1
    assert parsed.next_steps[0].question == "Follow-up question?"


@pytest.mark.asyncio
async def test_single_oversized_chat_frame_still_raises():
    """If the final frame alone exceeds max_bytes, raise RPCResponseTooLargeError."""
    cap = 2048
    big_text = "x" * 4000
    body = (
        ")]}'\n" + _make_chat_frame("short") + _make_chat_frame(big_text, final=True) + "\n"
    ).encode()
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(RPCResponseTooLargeError) as exc_info:
            await stream_post_with_size_cap(
                client,
                "https://example.test",
                body=b"",
                headers=None,
                max_bytes=cap,
            )
    assert exc_info.value.limit_bytes == cap
    assert exc_info.value.bytes_read == len(body)


@pytest.mark.asyncio
async def test_non_chat_batchexecute_response_is_not_compacted():
    """Regular batchexecute RPCs (string item[1] RPC id) keep strict cap errors."""
    cap = 512
    frames = []
    for i in range(10):
        data = json.dumps([["wrb.fr", "rLM1Ne", json.dumps(["payload", "x" * 80, i])]])
        frames.append(f"\n{len(data)}\n{data}")
    body = (")]}'\n" + "".join(frames) + "\n").encode()
    assert len(body) > cap

    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(RPCResponseTooLargeError):
            await stream_post_with_size_cap(
                client,
                "https://example.test",
                body=b"",
                headers=None,
                max_bytes=cap,
            )


@pytest.mark.asyncio
async def test_error_and_terminal_frames_survive_compaction():
    """Non-wrb.fr frames such as server error frames are preserved verbatim."""
    cap = 8000
    frames = [_make_chat_frame("a" * (i * 250)) for i in range(1, 20)]
    err_data = json.dumps([["er", None, 429]])
    frames.append(f"\n{len(err_data)}\n{err_data}")
    body = (")]}'\n" + "".join(frames) + "\n").encode()
    assert len(body) > cap

    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    async with httpx.AsyncClient(transport=transport) as client:
        response = await stream_post_with_size_cap(
            client,
            "https://example.test",
            body=b"",
            headers=None,
            max_bytes=cap,
        )

    assert err_data.encode() in response.content
