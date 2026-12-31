"""Decode suggested show metadata and preview clips."""

from __future__ import annotations

import base64
from typing import Any

from ..._types.immersive import ImmersivePreview, ImmersiveShow
from ...exceptions import DecodingError


def _slot(row: Any, index: int) -> Any:
    return row[index] if isinstance(row, list) and len(row) > index else None


def _text(row: Any, index: int) -> str | None:
    value = _slot(row, index)
    return value if isinstance(value, str) and value.strip() else None


def decode_shows(result: Any) -> list[ImmersiveShow]:
    if result is None or result == [] or result == [None]:
        return []
    rows = _slot(result, 0)
    if not isinstance(rows, list):
        raise DecodingError("Expected a list of suggested shows")
    shows = []
    for row in rows:
        premise = _text(row, 1)
        if not premise:
            raise DecodingError("Suggested show has no premise")
        meta = _slot(row, 3)
        spec = _slot(meta, 1)
        shows.append(
            ImmersiveShow(
                _text(row, 0) or "",
                premise,
                _text(meta, 0),
                _text(spec, 0),
                _text(spec, 1),
                _text(spec, 2),
            )
        )
    return shows


def decode_preview(result: Any) -> ImmersivePreview:
    try:
        audio = base64.b64decode(_text(result, 0) or "", validate=True)
    except ValueError:
        raise DecodingError("Invalid audio preview encoding") from None
    if not audio:
        raise DecodingError("Empty audio preview")
    duration = _slot(result, 2)
    seconds = _slot(duration, 0)
    nanos = _slot(duration, 1) or 0
    length = (
        seconds + nanos / 1e9
        if isinstance(seconds, (float, int)) and isinstance(nanos, (float, int))
        else None
    )
    return ImmersivePreview(audio, _text(result, 1) or "audio/mpeg", length)
