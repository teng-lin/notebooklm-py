"""Shared schema-drift helper for indexing into decoded RPC payloads.

``safe_index`` walks a nested list/tuple by integer keys with strict
semantics: drift raises ``UnknownRPCMethodError`` so callers fail fast
when Google's response shape moves out from under us. The legacy
``NOTEBOOKLM_STRICT_DECODE=0`` warn-and-return-``None`` opt-out was
retired in v0.7.0 (see ``docs/adr/0011-schema-validation-policy.md``);
strict is now the only mode.

This is the single shared point of policy for "the payload didn't look like
we expected" — call sites should migrate to ``safe_index`` rather than
hand-rolling ``try/except IndexError`` blocks.
"""

from __future__ import annotations

import reprlib
from dataclasses import dataclass
from typing import Any

from ...exceptions import UnknownRPCMethodError

__all__ = ["safe_index"]

_REPR_TRUNCATE = 200

# Use reprlib so we never materialize a huge repr just to slice it. Tune the
# knobs so the resulting representation stays close to ``repr(value)[:200]``
# semantics without recursing into giant inner structures.
_REPR = reprlib.Repr()
_REPR.maxstring = _REPR_TRUNCATE
_REPR.maxother = _REPR_TRUNCATE
_REPR.maxlist = 10
_REPR.maxtuple = 10
_REPR.maxdict = 10
_REPR.maxarray = 10
_REPR.maxset = 10
_REPR.maxfrozenset = 10
_REPR.maxdeque = 10
_REPR.maxlevel = 4


def _truncate(value: Any) -> str:
    """Return a length-bounded repr suitable for logs/exception attributes.

    Uses ``reprlib`` to avoid materialising the full repr of pathologically
    large/deep payloads before slicing.
    """
    text = _REPR.repr(value)
    if len(text) <= _REPR_TRUNCATE:
        return text
    return text[:_REPR_TRUNCATE] + "..."


def safe_index(
    data: Any,
    *path: int,
    method_id: str | int | None,
    source: str,
) -> Any:
    """Walk ``data`` by ``path`` indices with strict schema-drift handling.

    Args:
        data: Nested list/tuple structure (typically a decoded RPC payload).
        *path: Sequence of integer indices to descend.
        method_id: RPC method ID (for diagnostics on drift).
        source: Caller label identifying where the drift was observed
            (e.g. ``"_notebooks.list"``); included in logs and the raised
            exception's ``source`` attribute.

    Returns:
        The value at ``data[path[0]][path[1]]...`` on success.

    Raises:
        UnknownRPCMethodError: When descent fails — an out-of-range index, a
            non-indexable value (``None``/``int``), a missing key, or a
            ``str``/``bytes`` value at an intermediate hop (which is indexable
            but never a valid container, so descending it would silently yield a
            single character/byte instead of surfacing the shape drift). The
            exception carries ``method_id``, ``source``, ``path`` (truncated to
            where descent stopped), and a truncated ``data_at_failure`` repr.
    """
    current: Any = data
    for i, key in enumerate(path):
        # A str/bytes is indexable but is NEVER a valid container at an
        # *intermediate* descent hop in a decoded RPC payload: ``"abc"[0]``
        # silently returns ``"a"`` instead of descending into a nested list,
        # which would smuggle a bogus single-character "value" past drift
        # detection (the payload shape has actually moved). Reject it as drift
        # before indexing. (A string is fine as the returned *leaf* — the loop
        # never indexes the final value.)
        if isinstance(current, (str, bytes, bytearray)):
            failing_path = tuple(path[:i])
            raise UnknownRPCMethodError(
                f"safe_index drift at path {failing_path}[{key}]: cannot index "
                f"into {type(current).__name__} (expected a nested list/tuple)",
                method_id=method_id,
                path=failing_path,
                source=source,
                data_at_failure=_truncate(current),
            )
        try:
            current = current[key]
        except (IndexError, TypeError, KeyError) as exc:
            failing_path = tuple(path[:i])
            data_repr = _truncate(current)
            # method_id/source are appended by UnknownRPCMethodError.__str__
            # via its structured fields — don't duplicate them in the
            # message text.
            raise UnknownRPCMethodError(
                f"safe_index drift at path {failing_path}[{key}]",
                method_id=method_id,
                path=failing_path,
                source=source,
                data_at_failure=data_repr,
            ) from exc
    return current


@dataclass(frozen=True, slots=True)
class ChatStreamFrameInfo:
    """Compact summary of one parsed ``GenerateFreeFormStreamed`` JSON frame."""

    must_keep: bool = False
    parseable: bool = False
    saw_chat_wrb_fr: bool = False
    is_final: bool = False
    final_marked: bool = False
    marked_len: int = -1
    unmarked_len: int = -1
    has_turn_key: bool = False
    has_next_steps: bool = False
    has_empty_reason: bool = False
    has_drift: bool = False


def classify_chat_stream_frame(data: list[Any]) -> ChatStreamFrameInfo | None:
    """Classify one parsed JSON frame list from a chat stream response (ADR-0011).

    Returns ``None`` when the frame looks like a regular ``batchexecute`` RPC
    (string RPC id at ``item[1]``) so the caller aborts compaction and preserves
    the strict size-cap error.
    """
    import json

    must_keep = False
    parseable = False
    saw_chat_wrb_fr = False
    is_final = False
    final_marked = False
    marked_len = -1
    unmarked_len = -1
    has_turn_key = False
    has_next_steps = False
    has_empty_reason = False
    has_drift = False

    for item in data:
        if not isinstance(item, list) or len(item) < 2:
            must_keep = True
            continue
        tag = item[0]
        if tag != "wrb.fr":
            must_keep = True
            continue
        if len(item) < 3 or item[1] is not None:
            return None
        inner_json = item[2]
        if not isinstance(inner_json, str):
            must_keep = True
            continue
        try:
            inner = json.loads(inner_json)
        except ValueError:
            must_keep = True
            continue

        saw_chat_wrb_fr = True
        parseable = True
        if not isinstance(inner, list):
            continue

        env_is_final = len(inner) > 4 and inner[4] is True
        if env_is_final:
            is_final = True
        if (
            len(inner) > 5
            and isinstance(inner[5], list)
            and inner[5]
            and isinstance(inner[5][0], list)
            and inner[5][0]
        ):
            has_next_steps = True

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
            has_turn_key = True
        if len(row) > 3 and row[3] is not None:
            has_empty_reason = True

        type_block = row[4] if len(row) > 4 and isinstance(row[4], list) else None
        is_answer = type_block is not None and len(type_block) > 4 and type_block[4] == 1
        if text:
            if is_answer:
                if env_is_final:
                    final_marked = True
                if len(text) > marked_len:
                    marked_len = len(text)
            elif len(text) > unmarked_len:
                unmarked_len = len(text)
        elif not is_answer and ((len(row) > 4 and row[4] is not None) or len(row) <= 3):
            has_drift = True

    return ChatStreamFrameInfo(
        must_keep=must_keep,
        parseable=parseable,
        saw_chat_wrb_fr=saw_chat_wrb_fr,
        is_final=is_final,
        final_marked=final_marked,
        marked_len=marked_len,
        unmarked_len=unmarked_len,
        has_turn_key=has_turn_key,
        has_next_steps=has_next_steps,
        has_empty_reason=has_empty_reason,
        has_drift=has_drift,
    )
