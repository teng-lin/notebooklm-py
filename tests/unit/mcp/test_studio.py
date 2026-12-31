"""Unit tests for the artifact MCP tools.

Drives each tool through the in-memory FastMCP ``Client`` against a server bound
to the mocked ``NotebookLMClient``, asserting the serialized
``structured_content``. Covers each tool's happy path, name-vs-id resolution
reaching the tool, the per-``type`` ``studio_generate`` / ``studio_download``
enum dispatch, the start→status poll shape, and error projection.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock

import pytest

# Skip cleanly when the `mcp` extra (fastmcp) is absent; see conftest.py.
pytest.importorskip("fastmcp")

from fastmcp.exceptions import ToolError  # noqa: E402 - after importorskip guard

from notebooklm._app.generation_requests import (  # noqa: E402
    GenerationKind,
    generation_option_choices,
)
from notebooklm._idempotency import mark_unconfirmed  # noqa: E402
from notebooklm._types.artifacts import (  # noqa: E402
    QUIZ_VARIANT,
    ArtifactStatus,
    ArtifactTypeCode,
)
from notebooklm._types.mind_maps import MindMap, MindMapKind  # noqa: E402
from notebooklm._types.research import MindMapResult  # noqa: E402
from notebooklm.exceptions import (  # noqa: E402 - after importorskip guard
    ArtifactFeatureUnavailableError,
    ArtifactNotFoundError,
    ClientError,
    NetworkError,
    NotebookNotFoundError,
    RateLimitError,
    RPCError,
)
from notebooklm.types import (  # noqa: E402
    Artifact,
    ArtifactLookup,
    ArtifactLookupStatus,
    ArtifactSlide,
    ArtifactType,
    GenerationState,
    Note,
)

from .conftest import AsyncMock  # noqa: E402 - after importorskip guard

NB_ID = "11111111-1111-1111-1111-111111111111"
TASK_ID = "task-abc-123"

_GENERATION_KINDS: tuple[GenerationKind, ...] = (
    "audio",
    "video",
    "cinematic-video",
    "slide-deck",
    "revise-slide",
    "quiz",
    "flashcards",
    "infographic",
    "data-table",
    "mind-map",
    "report",
)
_KIND_OPTIONS = {kind: generation_option_choices(kind) for kind in _GENERATION_KINDS}


def _schema_enum(prop: dict[str, Any]) -> set[str] | None:
    """The JSON-schema ``enum`` for a tool param, or ``None`` if it has none.

    Handles BOTH shapes FastMCP/Pydantic emits: a required ``Literal`` renders a
    flat ``{"enum": [...]}``; an optional ``Literal[...] | None`` renders
    ``{"anyOf": [{"enum": [...], "type": "string"}, {"type": "null"}]}``. A
    free-text ``str``/``str | None`` param has no ``enum`` branch → ``None``.
    """
    if "enum" in prop:
        return set(prop["enum"])
    # ``anyOf`` is Pydantic v2's shape for ``T | None`` today; also scan ``oneOf``
    # so the helper survives a future schema-generation switch to the JSON-Schema
    # mutually-exclusive form rather than silently returning ``None``.
    for branch in (prop.get("anyOf") or []) + (prop.get("oneOf") or []):
        if "enum" in branch:
            return set(branch["enum"])
    return None


#: Real-``Artifact`` builders for the download core (it filters on
#: ``isinstance(a, Artifact)`` + the int type code + ``is_completed``).
_AUDIO_ARTIFACT = Artifact(
    id="art1",
    title="Podcast",
    _artifact_type=ArtifactTypeCode.AUDIO.value,
    status=int(ArtifactStatus.COMPLETED),
    created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
)
_QUIZ_ARTIFACT = Artifact(
    id="q1",
    title="Quiz",
    _artifact_type=ArtifactTypeCode.QUIZ.value,
    status=int(ArtifactStatus.COMPLETED),
    created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
    _variant=QUIZ_VARIANT,
)


@dataclass
class FakeArtifact:
    id: str
    title: str
    kind: ArtifactType = ArtifactType.AUDIO
    is_completed: bool = True
    created_at: datetime = field(default_factory=lambda: datetime(2024, 1, 1, tzinfo=timezone.utc))


@dataclass
class FakeMindMap:
    """Minimal ``MindMap`` stand-in for the rename/delete mind-map probes.

    ``rename_artifact`` reads ``.id`` + ``.kind`` off ``mind_maps.list`` rows;
    ``delete_artifact`` reads ``.id`` off ``mind_maps.list_note_backed`` rows.
    """

    id: str
    kind: MindMapKind = MindMapKind.INTERACTIVE


@dataclass
class FakeStatus:
    task_id: str
    status: GenerationState = GenerationState.COMPLETED
    url: str | None = "https://example.com/out.mp3"
    error: str | None = None
    error_code: str | None = None
    metadata: dict[str, Any] | None = None

    @property
    def is_complete(self) -> bool:
        return self.status == GenerationState.COMPLETED


# ---------------------------------------------------------------------------
# studio_list
# ---------------------------------------------------------------------------


@dataclass
class FakeNote:
    """Minimal ``Note`` stand-in for the merged ``studio_list`` projection."""

    id: str
    title: str
    content: str = ""
    created_at: datetime | None = None


#: Ids used across the merged studio_list / studio_delete tests.
_NOTE_ID = "dddddddd-dddd-dddd-dddd-dddddddddddd"


def _completed_artifact(art_id: str, title: str) -> Artifact:
    """A real completed audio ``Artifact`` (carries ``.kind`` / ``.status_str`` / ``.url``)."""
    return Artifact(
        id=art_id,
        title=title,
        _artifact_type=ArtifactTypeCode.AUDIO.value,
        status=int(ArtifactStatus.COMPLETED),
        created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
    )


async def test_studio_list_merges_notes_and_artifacts(mcp_call, mock_client) -> None:
    """``studio_list`` merges text notes AND artifacts into one ``items`` list."""
    mock_client.notes.list = AsyncMock(
        return_value=[FakeNote(id=_NOTE_ID, title="My Note", content="body")]
    )
    mock_client.artifacts.list = AsyncMock(return_value=[_completed_artifact("art1", "My Podcast")])
    result = await mcp_call("studio_list", {"notebook": NB_ID})
    sc = result.structured_content
    assert sc["notebook_id"] == NB_ID
    items = sc["items"]
    by_type = {it["type"]: it for it in items}
    # A text note item — the default (summary) list gives a bounded preview + the
    # full-body char_count, NOT the full ``content`` key (discovery token-saver).
    assert by_type["note"]["id"] == _NOTE_ID
    assert by_type["note"]["content_preview"] == "body"
    assert by_type["note"]["char_count"] == 4
    assert "content" not in by_type["note"]
    # … and an artifact item (hyphenated type + status_label + url).
    assert by_type["audio"]["id"] == "art1"
    assert by_type["audio"]["status_label"] == "completed"
    assert "url" in by_type["audio"]
    # Pagination meta is pinned (key is ``items``, never ``notes``/``artifacts``).
    assert sc["total"] == 2
    assert sc["offset"] == 0
    assert sc["has_more"] is False
    mock_client.notes.list.assert_awaited_once_with(NB_ID)
    mock_client.artifacts.list.assert_awaited_once_with(NB_ID)


async def test_studio_list_resolves_notebook_by_name(mcp_call, mock_client) -> None:
    @dataclass
    class FakeNotebook:
        id: str
        title: str

    mock_client.notebooks.list = AsyncMock(
        return_value=[FakeNotebook(id=NB_ID, title="My Notebook")]
    )
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[])
    result = await mcp_call("studio_list", {"notebook": "My Notebook"})
    assert result.structured_content["notebook_id"] == NB_ID
    assert result.structured_content["items"] == []
    mock_client.artifacts.list.assert_awaited_with(NB_ID)


async def test_studio_list_item_single_fetch(mcp_call, mock_client) -> None:
    """``studio_list(item=…)`` returns just the matched item as a 1-element list."""
    mock_client.notes.list = AsyncMock(
        return_value=[FakeNote(id=_NOTE_ID, title="My Note", content="body")]
    )
    mock_client.artifacts.list = AsyncMock(return_value=[_completed_artifact("art1", "My Podcast")])
    result = await mcp_call("studio_list", {"notebook": NB_ID, "item": "My Podcast"})
    sc = result.structured_content
    assert (sc["total"], sc["offset"], sc["has_more"]) == (1, 0, False)
    assert len(sc["items"]) == 1
    assert sc["items"][0]["id"] == "art1"
    assert sc["items"][0]["type"] == "audio"


async def test_studio_list_item_not_found_projects_tool_error(mcp_call, mock_client) -> None:
    """A ref that matches no note or artifact is a NOT_FOUND error."""
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[])
    with pytest.raises(ToolError) as excinfo:
        await mcp_call("studio_list", {"notebook": NB_ID, "item": "No Such Thing"})
    assert "NOT_FOUND" in str(excinfo.value)


async def test_studio_list_kind_filter(mcp_call, mock_client) -> None:
    """``kind`` filters the merged list to one ``type``."""
    mock_client.notes.list = AsyncMock(
        return_value=[FakeNote(id=_NOTE_ID, title="My Note", content="body")]
    )
    mock_client.artifacts.list = AsyncMock(return_value=[_completed_artifact("art1", "My Podcast")])
    result = await mcp_call("studio_list", {"notebook": NB_ID, "kind": "note"})
    items = result.structured_content["items"]
    assert len(items) == 1
    assert items[0]["type"] == "note"
    assert items[0]["id"] == _NOTE_ID


@pytest.mark.parametrize("bad", ["mind_map", "slide_deck", "note-backed", "bogus", "unknown"])
async def test_studio_list_rejects_unknown_kind(mcp_call, mock_client, bad) -> None:
    """An unknown/underscored ``kind`` rejects at the ``Literal`` schema boundary
    (pydantic ``literal_error``), NOT via the old runtime ``"unknown kind"`` VALIDATION
    path — mirroring ``studio_generate``'s out-of-enum option rejection. ``unknown`` is a
    display-only pass-through value, not a filterable kind, so it's rejected too; the
    underscored forms (``mind_map`` / ``slide_deck``) are not the hyphenated members."""
    with pytest.raises(ToolError) as exc:
        await mcp_call("studio_list", {"notebook": NB_ID, "kind": bad})
    msg = str(exc.value)
    assert "literal_error" in msg
    assert "VALIDATION" not in msg


async def test_studio_list_kind_enum_matches_studio_kinds(mcp_list_tools) -> None:
    """The ``kind`` param's schema ``enum`` is pinned equal to ``STUDIO_KINDS`` so the
    hand-spelled signature ``Literal`` can't drift from the runtime source of truth
    (``STUDIO_KINDS`` is a frozenset, so it can't BE the ``Literal`` directly).

    Also asserts ``"cinematic-video"`` is absent: it is a ``studio_generate.artifact_type``
    member but NOT an ``ArtifactType`` / studio kind, so a future ``ArtifactType`` addition
    can't silently widen this filter via a stale Literal."""
    from notebooklm.mcp.tools._studio_items import STUDIO_KINDS

    tools = await mcp_list_tools()
    schema = next(t for t in tools if t.name == "studio_list").inputSchema
    enum = _schema_enum(schema["properties"]["kind"])
    assert enum == STUDIO_KINDS
    assert enum is not None and len(enum) == 13
    assert "cinematic-video" not in enum


async def test_studio_list_summary_truncates_long_note(mcp_call, mock_client) -> None:
    """A note longer than NOTE_PREVIEW_CHARS → preview capped at NOTE_PREVIEW_CHARS + ``…``,
    ``char_count`` is the FULL body length, and the full ``content`` key is dropped."""
    from notebooklm.mcp.tools._studio_items import NOTE_PREVIEW_CHARS

    body = "x" * (NOTE_PREVIEW_CHARS + 50)
    mock_client.notes.list = AsyncMock(
        return_value=[FakeNote(id=_NOTE_ID, title="Long", content=body)]
    )
    mock_client.artifacts.list = AsyncMock(return_value=[])
    result = await mcp_call("studio_list", {"notebook": NB_ID})
    note = result.structured_content["items"][0]
    assert note["content_preview"] == "x" * NOTE_PREVIEW_CHARS + "…"
    assert note["char_count"] == NOTE_PREVIEW_CHARS + 50
    assert "content" not in note


@pytest.mark.parametrize(
    "body, expected_preview, expected_count",
    [
        pytest.param("y" * 200, "y" * 200, 200, id="exactly-preview-chars-no-ellipsis"),
        pytest.param("", "", 0, id="empty-body"),
        pytest.param(None, "", 0, id="none-body"),
    ],
)
async def test_studio_list_summary_boundary_and_empty(
    mcp_call, mock_client, body, expected_preview, expected_count
) -> None:
    """Boundary/empty note bodies: exactly NOTE_PREVIEW_CHARS chars → no ``…``; an empty
    or ``None`` body → ``content_preview=""`` / ``char_count=0`` (no crash)."""
    mock_client.notes.list = AsyncMock(
        return_value=[FakeNote(id=_NOTE_ID, title="Edge", content=body)]
    )
    mock_client.artifacts.list = AsyncMock(return_value=[])
    result = await mcp_call("studio_list", {"notebook": NB_ID})
    note = result.structured_content["items"][0]
    assert note["content_preview"] == expected_preview
    assert note["char_count"] == expected_count
    assert "content" not in note


async def test_studio_list_detail_full_returns_body(mcp_call, mock_client) -> None:
    """``detail="full"`` returns each note's full ``content`` (no preview/char_count)."""
    mock_client.notes.list = AsyncMock(
        return_value=[FakeNote(id=_NOTE_ID, title="My Note", content="the full body")]
    )
    mock_client.artifacts.list = AsyncMock(return_value=[])
    result = await mcp_call("studio_list", {"notebook": NB_ID, "detail": "full"})
    note = result.structured_content["items"][0]
    assert note["content"] == "the full body"
    assert "content_preview" not in note
    assert "char_count" not in note


async def test_studio_list_item_single_fetch_returns_full_body(mcp_call, mock_client) -> None:
    """``item=<note ref>`` returns the note's FULL ``content`` even under the default
    summary mode — the single-fetch path is how a full body stays reachable."""
    body = "z" * 500
    mock_client.notes.list = AsyncMock(
        return_value=[FakeNote(id=_NOTE_ID, title="My Note", content=body)]
    )
    mock_client.artifacts.list = AsyncMock(return_value=[])
    result = await mcp_call("studio_list", {"notebook": NB_ID, "item": "My Note"})
    note = result.structured_content["items"][0]
    assert note["content"] == body
    assert "content_preview" not in note


async def test_studio_list_summary_enriches_artifacts_with_meta(mcp_call, mock_client) -> None:
    """An artifact item gets no note-style preview/char_count, but summary DOES add
    ``created_at`` + ``generation_prompt`` (the #1925 sliver) — so it differs from full,
    which leaves the projection untouched."""
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[_completed_artifact("art1", "My Podcast")])
    summary = await mcp_call("studio_list", {"notebook": NB_ID})
    full = await mcp_call("studio_list", {"notebook": NB_ID, "detail": "full"})
    art = summary.structured_content["items"][0]
    # No note-body projection leaks onto an artifact.
    assert "content_preview" not in art
    assert "char_count" not in art
    # Summary surfaces the artifact metadata; full does not (scoped enrichment).
    assert "created_at" in art and "generation_prompt" in art
    assert "generation_prompt" not in full.structured_content["items"][0]


async def test_studio_list_rejects_bad_detail(mcp_call, mock_client) -> None:
    """A ``detail`` outside the compact|summary|full enum is rejected at the schema
    boundary (mirrors ``source_read``'s invalid-``detail`` test)."""
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[])
    with pytest.raises(ToolError):
        await mcp_call("studio_list", {"notebook": NB_ID, "detail": "bogus"})


async def test_studio_list_compact(mcp_call, mock_client) -> None:
    """``detail="compact"`` projects every item — note AND artifact — to a uniform
    5-field roster row (``id, title, type, status_label, created_at``), no body/url.

    A note carries its real ``created_at`` but no status (``status_label=None``); an
    artifact carries both. ``created_at`` is already-fetched data the default
    projection drops."""
    mock_client.notes.list = AsyncMock(
        return_value=[
            FakeNote(
                id=_NOTE_ID,
                title="My Note",
                content="x" * 500,
                created_at=datetime(2024, 1, 2, tzinfo=timezone.utc),
            )
        ]
    )
    mock_client.artifacts.list = AsyncMock(return_value=[_completed_artifact("art1", "My Podcast")])
    result = await mcp_call("studio_list", {"notebook": NB_ID, "detail": "compact"})
    items = {it["type"]: it for it in result.structured_content["items"]}
    assert set(items["note"]) == {"id", "title", "type", "status_label", "created_at"}
    assert items["note"] == {
        "id": _NOTE_ID,
        "title": "My Note",
        "type": "note",
        "status_label": None,
        "created_at": "2024-01-02T00:00:00+00:00",
    }
    assert set(items["audio"]) == {"id", "title", "type", "status_label", "created_at"}
    assert items["audio"]["status_label"] == "completed"
    assert items["audio"]["created_at"] == "2024-01-01T00:00:00+00:00"


async def test_studio_list_compact_null_created_at(mcp_call, mock_client) -> None:
    """A still-processing artifact (``created_at=None``) serializes ``created_at`` to
    ``None`` in the compact row — mirrors the source-side null test."""
    art = Artifact(
        id="art1",
        title="Generating",
        _artifact_type=ArtifactTypeCode.AUDIO.value,
        status=int(ArtifactStatus.PROCESSING),
        created_at=None,
    )
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[art])
    result = await mcp_call("studio_list", {"notebook": NB_ID, "detail": "compact"})
    row = result.structured_content["items"][0]
    assert set(row) == {"id", "title", "type", "status_label", "created_at"}
    assert row["created_at"] is None


async def test_studio_list_compact_composes_with_kind_filter(mcp_call, mock_client) -> None:
    """``detail="compact"`` still honors the ``kind`` filter (shaping is orthogonal)."""
    mock_client.notes.list = AsyncMock(return_value=[FakeNote(id=_NOTE_ID, title="N", content="b")])
    mock_client.artifacts.list = AsyncMock(return_value=[_completed_artifact("art1", "Pod")])
    result = await mcp_call("studio_list", {"notebook": NB_ID, "detail": "compact", "kind": "note"})
    rows = result.structured_content["items"]
    assert [r["type"] for r in rows] == ["note"]
    assert set(rows[0]) == {"id", "title", "type", "status_label", "created_at"}


async def test_studio_list_compact_item_path_unaffected(mcp_call, mock_client) -> None:
    """``item=<ref>`` returns the full item even with ``detail="compact"`` — the
    single-fetch path ignores ``detail`` (unchanged contract)."""
    mock_client.notes.list = AsyncMock(
        return_value=[FakeNote(id=_NOTE_ID, title="My Note", content="the full body")]
    )
    mock_client.artifacts.list = AsyncMock(return_value=[])
    result = await mcp_call(
        "studio_list", {"notebook": NB_ID, "item": "My Note", "detail": "compact"}
    )
    note = result.structured_content["items"][0]
    assert note["content"] == "the full body"
    assert "created_at" not in note


async def test_studio_items_created_at_opt_in() -> None:
    """``studio_items`` omits ``created_at`` by default (default paths byte-identical)
    and includes it only when ``include_created_at=True``."""
    from notebooklm.mcp.tools._studio_items import studio_items

    client = MagicMock()
    client.notes.list = AsyncMock(
        return_value=[
            FakeNote(
                id=_NOTE_ID,
                title="N",
                content="b",
                created_at=datetime(2024, 1, 2, tzinfo=timezone.utc),
            )
        ]
    )
    client.artifacts.list = AsyncMock(return_value=[])
    default = await studio_items(client, NB_ID)
    assert "created_at" not in default[0]
    enriched = await studio_items(client, NB_ID, include_created_at=True)
    assert enriched[0]["created_at"] == "2024-01-02T00:00:00+00:00"


async def test_studio_items_artifact_meta_opt_in() -> None:
    """``include_artifact_meta`` adds ``created_at`` + ``generation_prompt`` to ARTIFACT
    items only; notes are untouched and the default output is unchanged (#1925)."""
    from notebooklm.mcp.tools._studio_items import studio_items

    art = Artifact(
        id="art1",
        title="Pod",
        _artifact_type=ArtifactTypeCode.AUDIO.value,
        status=int(ArtifactStatus.COMPLETED),
        created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
        generation_prompt="Summarize the intro",
    )
    client = MagicMock()
    client.notes.list = AsyncMock(return_value=[FakeNote(id=_NOTE_ID, title="N", content="b")])
    client.artifacts.list = AsyncMock(return_value=[art])

    default = await studio_items(client, NB_ID)
    art_row = next(it for it in default if it["type"] == "audio")
    assert "generation_prompt" not in art_row
    assert "created_at" not in art_row
    assert "duration_seconds" not in art_row
    assert "slide_count" not in art_row
    assert "source_count" not in art_row

    enriched = await studio_items(client, NB_ID, include_artifact_meta=True)
    art_row = next(it for it in enriched if it["type"] == "audio")
    assert art_row["generation_prompt"] == "Summarize the intro"
    assert art_row["created_at"] == "2024-01-01T00:00:00+00:00"
    # Notes are unaffected by the artifact-only flag.
    note_row = next(it for it in enriched if it["type"] == "note")
    assert "generation_prompt" not in note_row
    assert "created_at" not in note_row
    assert "duration_seconds" not in note_row
    assert "slide_count" not in note_row
    assert "source_count" not in note_row


async def test_studio_list_summary_artifact_carries_created_at_and_prompt(
    mcp_call, mock_client
) -> None:
    """Sliver of #1925: summary-mode (default) artifact rows surface ``created_at`` +
    ``generation_prompt`` (already decoded on the row), matching how notes get a
    preview + char_count."""
    art = Artifact(
        id="art1",
        title="My Podcast",
        _artifact_type=ArtifactTypeCode.AUDIO.value,
        status=int(ArtifactStatus.COMPLETED),
        created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
        generation_prompt="Summarize the intro",
    )
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[art])
    result = await mcp_call("studio_list", {"notebook": NB_ID})
    row = result.structured_content["items"][0]
    assert row["created_at"] == "2024-01-01T00:00:00+00:00"
    assert row["generation_prompt"] == "Summarize the intro"


@pytest.mark.parametrize("single_item", [False, True], ids=["summary", "item"])
async def test_studio_list_inspection_uses_decoded_metadata(
    mcp_call, mock_client, single_item: bool
) -> None:
    """Inspection projects listing metadata without a download or per-item fetch."""
    slide = ArtifactSlide(None, None, None, "diagram", "slide text")
    artifacts = [
        Artifact(
            id="audio-id",
            title="Podcast",
            _artifact_type=ArtifactTypeCode.AUDIO.value,
            status=int(ArtifactStatus.COMPLETED),
            duration_seconds=872.489796,
            source_ids=("source-a", "source-b"),
        ),
        Artifact(
            id="video-id",
            title="Video",
            _artifact_type=ArtifactTypeCode.VIDEO.value,
            status=int(ArtifactStatus.COMPLETED),
            duration_seconds=0.0,
        ),
        Artifact(
            id="slides-id",
            title="Deck",
            _artifact_type=ArtifactTypeCode.SLIDE_DECK.value,
            status=int(ArtifactStatus.COMPLETED),
            slides=(slide, slide, slide),
            source_ids=("source-a",),
        ),
    ]
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=artifacts)
    rows = []
    if single_item:
        for art in artifacts:
            result = await mcp_call(
                "studio_list", {"notebook": NB_ID, "item": art.title, "detail": "compact"}
            )
            rows.extend(result.structured_content["items"])
    else:
        result = await mcp_call("studio_list", {"notebook": NB_ID})
        rows = result.structured_content["items"]

    assert [row["duration_seconds"] for row in rows] == [872.489796, 0.0, None]
    assert [row["slide_count"] for row in rows] == [None, None, 3]
    assert [row["source_count"] for row in rows] == [2, None, 1]
    assert mock_client.artifacts.list.await_count == (3 if single_item else 1)
    assert mock_client.notes.list.await_count == (3 if single_item else 1)
    for row in rows:
        assert "slides" not in row  # Keep rendered text/images out of the summary.
        assert "question_count" not in row  # Unobserved metadata stays unimplemented.
        assert "generation_duration" not in row
        assert "generator_version" not in row


@pytest.mark.parametrize(
    "type_code, status",
    [
        (ArtifactTypeCode.AUDIO, ArtifactStatus.PROCESSING),
        (ArtifactTypeCode.SLIDE_DECK, ArtifactStatus.COMPLETED),
        (ArtifactTypeCode.MIND_MAP, ArtifactStatus.COMPLETED),
    ],
)
async def test_studio_list_absent_metadata_is_unknown(
    mcp_call, mock_client, type_code: ArtifactTypeCode, status: ArtifactStatus
) -> None:
    """Missing listing metadata remains null for pending and completed artifacts."""
    art = Artifact(id="art1", title="Missing metadata", _artifact_type=type_code, status=status)
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[art])

    result = await mcp_call("studio_list", {"notebook": NB_ID})
    row = result.structured_content["items"][0]
    assert row["duration_seconds"] is None
    assert row["slide_count"] is None
    assert row["source_count"] is None


async def test_studio_list_full_artifact_omits_prompt(mcp_call, mock_client) -> None:
    """``detail="full"`` leaves the artifact projection untouched — no ``generation_prompt``
    (the enrichment is scoped to summary mode)."""
    art = _completed_artifact("art1", "My Podcast")
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[art])
    result = await mcp_call("studio_list", {"notebook": NB_ID, "detail": "full"})
    row = result.structured_content["items"][0]
    assert "generation_prompt" not in row
    assert "duration_seconds" not in row
    assert "slide_count" not in row
    assert "source_count" not in row


# ---------------------------------------------------------------------------
# studio_generate
# ---------------------------------------------------------------------------


async def test_artifact_generate_audio(mcp_call, mock_client) -> None:
    mock_client.artifacts.generate_audio = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    result = await mcp_call("studio_generate", {"notebook": NB_ID, "artifact_type": "audio"})
    assert result.structured_content["kind"] == "audio"
    assert result.structured_content["task_id"] == TASK_ID
    mock_client.artifacts.generate_audio.assert_awaited_once()
    # notebook id is the first positional arg.
    assert mock_client.artifacts.generate_audio.await_args.args[0] == NB_ID


async def test_artifact_generate_quiz_routes_to_quiz(mcp_call, mock_client) -> None:
    mock_client.artifacts.generate_quiz = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    result = await mcp_call("studio_generate", {"notebook": NB_ID, "artifact_type": "quiz"})
    assert result.structured_content["kind"] == "quiz"
    mock_client.artifacts.generate_quiz.assert_awaited_once()


async def test_artifact_generate_video_routes_to_video(mcp_call, mock_client) -> None:
    mock_client.artifacts.generate_video = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    await mcp_call("studio_generate", {"notebook": NB_ID, "artifact_type": "video"})
    mock_client.artifacts.generate_video.assert_awaited_once()


async def test_artifact_generate_report_routes_to_report(mcp_call, mock_client) -> None:
    mock_client.artifacts.generate_report = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    await mcp_call(
        "studio_generate",
        {"notebook": NB_ID, "artifact_type": "report", "report_format": "study-guide"},
    )
    mock_client.artifacts.generate_report.assert_awaited_once()


async def test_artifact_generate_passes_source_ids(mcp_call, mock_client) -> None:
    # Full-UUID source ids take resolve_source's fast path (no listing) and pass
    # straight through — the style MCP supplies.
    src_a = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    src_b = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    mock_client.artifacts.generate_audio = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    result = await mcp_call(
        "studio_generate",
        {"notebook": NB_ID, "artifact_type": "audio", "source_ids": [src_a, src_b]},
    )
    kwargs = mock_client.artifacts.generate_audio.await_args.kwargs
    assert kwargs["source_ids"] == (src_a, src_b)
    # A source-scoped generation echoes the resolved canonical source_ids (#1808).
    assert result.structured_content["source_ids"] == [src_a, src_b]


async def test_artifact_generate_resolves_source_id_prefix(mcp_call, mock_client) -> None:
    """A non-UUID source ref is resolved to its full id (like every sibling tool),
    not forwarded raw to the backend."""

    @dataclass
    class _Src:
        id: str
        title: str = "Doc"

    full = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    mock_client.sources.list = AsyncMock(return_value=[_Src(id=full)])
    mock_client.artifacts.generate_audio = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    await mcp_call(
        "studio_generate",
        {"notebook": NB_ID, "artifact_type": "audio", "source_ids": [full[:12]]},
    )
    kwargs = mock_client.artifacts.generate_audio.await_args.kwargs
    assert kwargs["source_ids"] == (full,)


async def test_artifact_generate_two_title_refs_list_once_order_preserved(
    mcp_call, mock_client
) -> None:
    """Two non-UUID refs resolve via a single ``sources.list`` snapshot, in input order."""

    @dataclass
    class _Src:
        id: str
        title: str | None

    src_a = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    src_b = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    mock_client.sources.list = AsyncMock(
        return_value=[_Src(id=src_a, title="Alpha"), _Src(id=src_b, title="Beta")]
    )
    mock_client.artifacts.generate_audio = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    await mcp_call(
        "studio_generate",
        {"notebook": NB_ID, "artifact_type": "audio", "source_ids": ["Beta", "Alpha"]},
    )
    mock_client.sources.list.assert_awaited_once_with(NB_ID)
    kwargs = mock_client.artifacts.generate_audio.await_args.kwargs
    assert kwargs["source_ids"] == (src_b, src_a)


async def test_artifact_generate_omitting_source_ids_uses_all(mcp_call, mock_client) -> None:
    """Omitting ``source_ids`` must pass ``source_ids=None`` (=> all sources), NOT an
    empty tuple. An empty list reaches the backend as 'zero sources', which it refuses
    for source-needing kinds (quiz/audio/flashcards), returning a null id surfaced as
    '… generation is unavailable'."""
    mock_client.artifacts.generate_audio = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    await mcp_call("studio_generate", {"notebook": NB_ID, "artifact_type": "audio"})
    kwargs = mock_client.artifacts.generate_audio.await_args.kwargs
    assert kwargs["source_ids"] is None


async def test_artifact_generate_empty_source_ids_uses_all(mcp_call, mock_client) -> None:
    """An EXPLICIT empty list is the same contract as omitting: => None (all sources),
    never [] (which the backend refuses). Pins the full empty-vs-None contract."""
    mock_client.artifacts.generate_audio = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    await mcp_call(
        "studio_generate", {"notebook": NB_ID, "artifact_type": "audio", "source_ids": []}
    )
    kwargs = mock_client.artifacts.generate_audio.await_args.kwargs
    assert kwargs["source_ids"] is None


# Full-UUID source ids take resolve_source's fast path (no listing needed), so the
# string-shape coercion tests below need no ``sources.list`` mock.
_SRC_A = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
_SRC_B = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"


async def test_artifact_generate_source_ids_json_string(mcp_call, mock_client) -> None:
    """``source_ids`` sent as a JSON-array string is tolerated (coerce_list)."""
    mock_client.artifacts.generate_audio = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    await mcp_call(
        "studio_generate",
        {"notebook": NB_ID, "artifact_type": "audio", "source_ids": f'["{_SRC_A}","{_SRC_B}"]'},
    )
    kwargs = mock_client.artifacts.generate_audio.await_args.kwargs
    assert kwargs["source_ids"] == (_SRC_A, _SRC_B)


async def test_artifact_generate_source_ids_comma_string(mcp_call, mock_client) -> None:
    """``source_ids`` sent as a comma-separated string is tolerated (coerce_list)."""
    mock_client.artifacts.generate_audio = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    await mcp_call(
        "studio_generate",
        {"notebook": NB_ID, "artifact_type": "audio", "source_ids": f"{_SRC_A},{_SRC_B}"},
    )
    kwargs = mock_client.artifacts.generate_audio.await_args.kwargs
    assert kwargs["source_ids"] == (_SRC_A, _SRC_B)


async def test_artifact_generate_source_ids_scalar_string(mcp_call, mock_client) -> None:
    """``source_ids`` sent as a bare scalar string is tolerated (coerce_list)."""
    mock_client.artifacts.generate_audio = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    await mcp_call(
        "studio_generate",
        {"notebook": NB_ID, "artifact_type": "audio", "source_ids": _SRC_A},
    )
    kwargs = mock_client.artifacts.generate_audio.await_args.kwargs
    assert kwargs["source_ids"] == (_SRC_A,)


async def test_artifact_generate_source_ids_empty_string_uses_all(mcp_call, mock_client) -> None:
    """An empty string coerces to [] => collapses to None (all sources)."""
    mock_client.artifacts.generate_audio = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    await mcp_call(
        "studio_generate",
        {"notebook": NB_ID, "artifact_type": "audio", "source_ids": ""},
    )
    kwargs = mock_client.artifacts.generate_audio.await_args.kwargs
    assert kwargs["source_ids"] is None


async def test_artifact_generate_source_ids_whitespace_uses_all(mcp_call, mock_client) -> None:
    """A whitespace-only string coerces to [] => collapses to None (all sources)."""
    mock_client.artifacts.generate_audio = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    await mcp_call(
        "studio_generate",
        {"notebook": NB_ID, "artifact_type": "audio", "source_ids": "   "},
    )
    kwargs = mock_client.artifacts.generate_audio.await_args.kwargs
    assert kwargs["source_ids"] is None


async def test_artifact_generate_unknown_type_is_validation_error(mcp_call, mock_client) -> None:
    """An unknown artifact_type is rejected at the Literal schema boundary."""
    with pytest.raises(ToolError) as excinfo:
        await mcp_call("studio_generate", {"notebook": NB_ID, "artifact_type": "bogus"})
    assert "audio" in str(excinfo.value) and "report" in str(excinfo.value)


async def test_artifact_generate_bad_language_is_validation_error(mcp_call, mock_client) -> None:
    """An unsupported ``language`` projects as VALIDATION up front (not forwarded raw)."""
    mock_client.artifacts.generate_audio = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    with pytest.raises(ToolError) as excinfo:
        await mcp_call(
            "studio_generate",
            {"notebook": NB_ID, "artifact_type": "audio", "language": "klingon"},
        )
    assert "VALIDATION" in str(excinfo.value)
    mock_client.artifacts.generate_audio.assert_not_called()


async def test_artifact_generate_valid_language_passes(mcp_call, mock_client) -> None:
    """A supported language code is accepted and forwarded."""
    mock_client.artifacts.generate_audio = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    result = await mcp_call(
        "studio_generate",
        {"notebook": NB_ID, "artifact_type": "audio", "language": "es"},
    )
    assert result.structured_content["kind"] == "audio"
    mock_client.artifacts.generate_audio.assert_awaited_once()


@pytest.mark.parametrize(
    ("artifact_type", "method"),
    [("quiz", "generate_quiz"), ("flashcards", "generate_flashcards")],
)
async def test_artifact_generate_quiz_family_language(
    mcp_call, mock_client, artifact_type, method
) -> None:
    """quiz/flashcards omit language unless given; an explicit code is forwarded."""
    generate = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    setattr(mock_client.artifacts, method, generate)
    await mcp_call("studio_generate", {"notebook": NB_ID, "artifact_type": artifact_type})
    await mcp_call(
        "studio_generate",
        {"notebook": NB_ID, "artifact_type": artifact_type, "language": "vi"},
    )
    assert "language" not in generate.await_args_list[0].kwargs
    assert generate.await_args_list[1].kwargs["language"] == "vi"


# ---------------------------------------------------------------------------
# studio_generate — per-kind options (#1654)
# ---------------------------------------------------------------------------


async def test_artifact_generate_video_options(mcp_call, mock_client) -> None:
    """video format/style/style_prompt all reach generate_video (custom style path)."""
    mock_client.artifacts.generate_video = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    await mcp_call(
        "studio_generate",
        {
            "notebook": NB_ID,
            "artifact_type": "video",
            "video_format": "brief",
            "style": "custom",
            "style_prompt": "hand-drawn diagrams",
        },
    )
    kwargs = mock_client.artifacts.generate_video.await_args.kwargs
    assert kwargs["video_format"].name == "BRIEF"
    assert kwargs["video_style"].name == "CUSTOM"
    assert kwargs["style_prompt"] == "hand-drawn diagrams"


async def test_artifact_generate_slide_deck_options(mcp_call, mock_client) -> None:
    mock_client.artifacts.generate_slide_deck = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    await mcp_call(
        "studio_generate",
        {
            "notebook": NB_ID,
            "artifact_type": "slide-deck",
            "deck_format": "presenter",
            "deck_length": "short",
        },
    )
    kwargs = mock_client.artifacts.generate_slide_deck.await_args.kwargs
    assert kwargs["slide_format"].name == "PRESENTER_SLIDES"
    assert kwargs["slide_length"].name == "SHORT"


async def test_artifact_generate_infographic_options(mcp_call, mock_client) -> None:
    mock_client.artifacts.generate_infographic = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    await mcp_call(
        "studio_generate",
        {
            "notebook": NB_ID,
            "artifact_type": "infographic",
            "orientation": "portrait",
            "detail": "detailed",
            "style": "professional",
        },
    )
    kwargs = mock_client.artifacts.generate_infographic.await_args.kwargs
    assert kwargs["orientation"].name == "PORTRAIT"
    assert kwargs["detail_level"].name == "DETAILED"
    assert kwargs["style"].name == "PROFESSIONAL"


async def test_artifact_generate_mind_map_interactive_default(mcp_call, mock_client) -> None:
    """Omitted ``map_kind`` defaults to interactive → routes to ``mind_maps.generate``."""
    mock_client.mind_maps.generate = AsyncMock(return_value={"id": "mm1"})
    await mcp_call("studio_generate", {"notebook": NB_ID, "artifact_type": "mind-map"})
    mock_client.mind_maps.generate.assert_awaited_once()
    mock_client.artifacts.generate_mind_map.assert_not_called()


_MM_TREE = {"name": "root", "children": [{"name": "child", "children": []}]}


def _interactive_mind_map(tree: dict[str, Any] | None) -> MindMap:
    """Realistic interactive-generate result: a populated (or empty) ``MindMap``."""
    return MindMap(
        id="mm1",
        notebook_id=NB_ID,
        title="Mind Map",
        kind=MindMapKind.INTERACTIVE,
        tree=tree,
    )


async def test_artifact_generate_mind_map_payload_is_synchronous(mcp_call, mock_client) -> None:
    """Mind-map generation renders synchronously (#1908): its payload carries the
    rendered map inline under ``mind_map`` and returns NO pollable ``task_id`` (nor
    ``status``), unlike every other kind which returns a ``task_id`` to poll.

    The interactive generate returns a ``MindMap``; the payload normalizes it to the
    bare ``{name, children}`` node tree (not the ``MindMap`` wrapper) so an agent
    reads the root node directly (#1914)."""
    mock_client.mind_maps.generate = AsyncMock(return_value=_interactive_mind_map(_MM_TREE))
    result = await mcp_call("studio_generate", {"notebook": NB_ID, "artifact_type": "mind-map"})
    payload = result.structured_content
    assert payload["kind"] == "mind-map"
    assert payload["mind_map"] == _MM_TREE
    assert payload["mind_map"]["name"] == "root"  # root node accessible, not a wrapper
    assert payload["mind_map_id"] == "mm1"  # handle preserved (no task_id to reference by)
    assert "task_id" not in payload
    assert "status" not in payload


async def test_artifact_generate_mind_map_empty_result_takes_sync_branch(
    mcp_call, mock_client
) -> None:
    """An empty backend map (``MindMap`` with ``tree=None``) still takes the
    synchronous mind-map branch (#1908 review): branching on the KIND, not on a
    populated tree, keeps it out of the poll-shape path — and normalization surfaces
    ``mind_map=None`` (not an opaque wrapper) so empty is detectable (#1914). The
    ``mind_map_id`` handle is still preserved even when the tree is absent."""
    mock_client.mind_maps.generate = AsyncMock(return_value=_interactive_mind_map(None))
    result = await mcp_call("studio_generate", {"notebook": NB_ID, "artifact_type": "mind-map"})
    payload = result.structured_content
    assert payload["kind"] == "mind-map"
    assert payload["mind_map"] is None
    assert payload["mind_map_id"] == "mm1"
    assert "task_id" not in payload
    assert "status" not in payload


async def test_artifact_generate_mind_map_non_dict_tree_coerced_to_none(
    mcp_call, mock_client
) -> None:
    """A non-dict backend value under the tree attribute (``MindMapResult.mind_map``
    is typed ``Any``) is coerced to ``None`` rather than forwarded, so the
    tree-or-``null`` contract holds and ``mind_map["name"]`` is never unsafe (#1914
    review)."""
    mock_client.artifacts.generate_mind_map = AsyncMock(
        return_value=MindMapResult(mind_map="unexpected raw string", note_id="note1")
    )
    result = await mcp_call(
        "studio_generate",
        {"notebook": NB_ID, "artifact_type": "mind-map", "map_kind": "note-backed"},
    )
    payload = result.structured_content
    assert payload["mind_map"] is None
    assert payload["mind_map_id"] == "note1"


async def test_artifact_generate_mind_map_note_backed_routes(mcp_call, mock_client) -> None:
    """``map_kind=note-backed`` routes to ``artifacts.generate_mind_map`` instead."""
    mock_client.artifacts.generate_mind_map = AsyncMock(
        return_value=MindMapResult(mind_map=_MM_TREE, note_id="note1")
    )
    await mcp_call(
        "studio_generate",
        {"notebook": NB_ID, "artifact_type": "mind-map", "map_kind": "note-backed"},
    )
    mock_client.artifacts.generate_mind_map.assert_awaited_once()
    mock_client.mind_maps.generate.assert_not_called()


async def test_artifact_generate_mind_map_note_backed_payload_is_bare_tree(
    mcp_call, mock_client
) -> None:
    """Note-backed generate returns a ``MindMapResult`` whose tree is at ``.mind_map``;
    the payload normalizes it to the same bare ``{name, children}`` node tree as the
    interactive kind so the access path is uniform across ``map_kind`` (#1914)."""
    mock_client.artifacts.generate_mind_map = AsyncMock(
        return_value=MindMapResult(mind_map=_MM_TREE, note_id="note1")
    )
    result = await mcp_call(
        "studio_generate",
        {"notebook": NB_ID, "artifact_type": "mind-map", "map_kind": "note-backed"},
    )
    payload = result.structured_content
    assert payload["kind"] == "mind-map"
    assert payload["mind_map"] == _MM_TREE
    assert payload["mind_map"]["name"] == "root"
    assert "task_id" not in payload


async def test_artifact_generate_mind_map_note_backed_empty_is_null(mcp_call, mock_client) -> None:
    """An empty note-backed result (``MindMapResult`` with ``mind_map=None``)
    surfaces ``mind_map=None`` — detectable, not an opaque non-``None`` wrapper (#1914)."""
    mock_client.artifacts.generate_mind_map = AsyncMock(return_value=MindMapResult(mind_map=None))
    result = await mcp_call(
        "studio_generate",
        {"notebook": NB_ID, "artifact_type": "mind-map", "map_kind": "note-backed"},
    )
    payload = result.structured_content
    assert payload["kind"] == "mind-map"
    assert payload["mind_map"] is None


async def test_artifact_generate_mind_map_forwards_instructions(mcp_call, mock_client) -> None:
    """``instructions`` reaches the mind-map client call (the dropped-instructions fix).

    MCP stores the tool ``instructions`` arg as ``raw_args["description"]``, but the
    mind-map plan reads ``raw_args["instructions"]`` — so MCP also sets that key. Without
    the fix, mind-map instructions were silently discarded.
    """
    mock_client.mind_maps.generate = AsyncMock(return_value={"id": "mm1"})
    await mcp_call(
        "studio_generate",
        {
            "notebook": NB_ID,
            "artifact_type": "mind-map",
            "instructions": "focus on the timeline",
        },
    )
    kwargs = mock_client.mind_maps.generate.await_args.kwargs
    assert kwargs["instructions"] == "focus on the timeline"


@pytest.mark.parametrize(
    "artifact_type,opts",
    [
        ("video", {"style": "professional"}),  # infographic-only value, invalid for video
        ("infographic", {"style": "classic"}),  # video-only value, invalid for infographic
    ],
    ids=["video-bad-style", "infographic-bad-style"],
)
async def test_artifact_generate_cross_kind_style_is_validation_error(
    mcp_call, mock_client, artifact_type: str, opts: dict
) -> None:
    """A ``style`` value that IS in the global union Literal but invalid for THIS kind
    projects as VALIDATION via the neutral option contract.

    ``style`` is a single union Literal (video ∪ infographic), so these values pass
    the schema boundary and must be narrowed per-kind at runtime — proving the
    video/infographic style sets stay enforced separately (they overlap only on
    auto/anime/kawaii).
    """
    with pytest.raises(ToolError) as excinfo:
        await mcp_call(
            "studio_generate",
            {"notebook": NB_ID, "artifact_type": artifact_type, **opts},
        )
    msg = str(excinfo.value)
    assert "VALIDATION" in msg
    # ...and NOT a boundary rejection: these values are in the global union Literal,
    # so they pass Pydantic and are caught by the runtime per-kind narrowing.
    assert "literal_error" not in msg


@pytest.mark.parametrize(
    "artifact_type,opts,accepted",
    [
        (
            "report",
            {"report_format": "nonsense"},
            ("briefing-doc", "study-guide", "blog-post", "custom"),
        ),
        ("mind-map", {"map_kind": "bogus"}, ("interactive", "note-backed")),
        ("slide-deck", {"deck_format": "nonsense"}, ("detailed", "presenter")),
        # A value outside the GLOBAL union ``style`` Literal rejects at the boundary
        # too (distinct from the cross-kind cases above, which ARE in the union).
        (
            "video",
            {"style": "nonsense"},
            tuple(
                # sorted() so the parametrize id / member order is deterministic
                # across runs (set iteration order varies with hash randomization).
                sorted(
                    set(_KIND_OPTIONS["video"]["style"])
                    | set(_KIND_OPTIONS["infographic"]["style"])
                )
            ),
        ),
    ],
    ids=["bad-report-format", "bad-map-kind", "bad-deck-format", "out-of-union-style"],
)
async def test_artifact_generate_bad_option_value_is_schema_boundary_error(
    mcp_call, mock_client, artifact_type: str, opts: dict, accepted: tuple[str, ...]
) -> None:
    """An out-of-enum value for a ``Literal`` option rejects at the schema boundary
    (pydantic ``literal_error``), surfacing the accepted members — NOT the runtime
    ``"VALIDATION"`` projection (which only fires for values that pass the boundary,
    i.e. the cross-kind ``style`` cases above).

    This is the point of the Literal typing: bad values reject earlier (no
    ``"VALIDATION"`` substring — same as the unknown-``artifact_type`` case), with
    the schema enum surfaced to the agent. The ``"VALIDATION" not in`` +
    ``literal_error in`` assertions are what actually distinguish a boundary
    rejection from the runtime path (both list the accepted members)."""
    with pytest.raises(ToolError) as excinfo:
        await mcp_call(
            "studio_generate",
            {"notebook": NB_ID, "artifact_type": artifact_type, **opts},
        )
    msg = str(excinfo.value)
    assert all(member in msg for member in accepted)
    assert "VALIDATION" not in msg
    assert "literal_error" in msg


@pytest.mark.parametrize(
    "artifact_type,opts",
    [
        ("audio", {"orientation": "landscape"}),  # shared REST parity case
        ("quiz", {"orientation": "portrait"}),  # infographic option on quiz
        ("video", {"deck_format": "presenter"}),  # slide-deck option on video
        ("audio", {"video_format": "brief"}),  # video option on audio
        ("video", {"map_kind": "interactive"}),  # mind-map option on video
        ("cinematic-video", {"style": "classic"}),  # cinematic-video exposes NO options
    ],
    ids=[
        "orientation-on-audio",
        "orientation-on-quiz",
        "deck-on-video",
        "video-on-audio",
        "mapkind-on-video",
        "style-on-cinematic",
    ],
)
async def test_artifact_generate_wrong_kind_option_is_validation_error(
    mcp_call, mock_client, artifact_type: str, opts: dict
) -> None:
    """An option valid for some OTHER kind is rejected, not silently ignored.

    The MCP layer only parses the schema; the neutral request builder owns this
    semantic rejection before any resource lookup.
    """
    with pytest.raises(ToolError) as excinfo:
        await mcp_call(
            "studio_generate",
            {"notebook": NB_ID, "artifact_type": artifact_type, **opts},
        )
    assert "VALIDATION" in str(excinfo.value)
    if artifact_type == "audio" and opts == {"orientation": "landscape"}:
        assert (
            "option 'orientation' is not valid for generation kind 'audio'; "
            "this kind accepts ['audio_format', 'audio_length']"
        ) in str(excinfo.value)


async def test_artifact_generate_wrong_kind_message_for_optionless_kind(
    mcp_call, mock_client
) -> None:
    """A kind with no per-kind options reports that clearly (not ``accepts []``)."""
    with pytest.raises(ToolError) as excinfo:
        await mcp_call(
            "studio_generate",
            {"notebook": NB_ID, "artifact_type": "cinematic-video", "style": "classic"},
        )
    assert "no per-kind options" in str(excinfo.value)


async def test_artifact_generate_style_prompt_requires_custom(mcp_call, mock_client) -> None:
    """``style_prompt`` without ``style=custom`` is rejected (core cross-field rule)."""
    mock_client.artifacts.generate_video = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    with pytest.raises(ToolError) as excinfo:
        await mcp_call(
            "studio_generate",
            {"notebook": NB_ID, "artifact_type": "video", "style_prompt": "hand-drawn"},
        )
    assert "VALIDATION" in str(excinfo.value)


def test_kind_options_match_core_maps() -> None:
    """The MCP schema's neutral choice authority matches the CLI enum maps."""
    from notebooklm.cli import generate_cmd as gp

    assert _KIND_OPTIONS["audio"]["audio_format"] == tuple(gp._AUDIO_FORMAT_MAP)
    assert _KIND_OPTIONS["audio"]["audio_length"] == tuple(gp._AUDIO_LENGTH_MAP)
    assert _KIND_OPTIONS["video"]["video_format"] == tuple(gp._VIDEO_FORMAT_MAP)
    assert _KIND_OPTIONS["video"]["style"] == tuple(gp._VIDEO_STYLE_MAP)
    assert _KIND_OPTIONS["slide-deck"]["deck_format"] == tuple(gp._SLIDE_FORMAT_MAP)
    assert _KIND_OPTIONS["slide-deck"]["deck_length"] == tuple(gp._SLIDE_LENGTH_MAP)
    assert _KIND_OPTIONS["quiz"]["quantity"] == tuple(gp._QUIZ_QUANTITY_MAP)
    assert _KIND_OPTIONS["quiz"]["difficulty"] == tuple(gp._QUIZ_DIFFICULTY_MAP)
    # flashcards reuses the same core maps today; pin independently so a future
    # flashcards-specific map can't drift the MCP set unnoticed.
    assert _KIND_OPTIONS["flashcards"]["quantity"] == tuple(gp._QUIZ_QUANTITY_MAP)
    assert _KIND_OPTIONS["flashcards"]["difficulty"] == tuple(gp._QUIZ_DIFFICULTY_MAP)
    assert _KIND_OPTIONS["infographic"]["orientation"] == tuple(gp._INFOGRAPHIC_ORIENTATION_MAP)
    assert _KIND_OPTIONS["infographic"]["detail"] == tuple(gp._INFOGRAPHIC_DETAIL_MAP)
    assert _KIND_OPTIONS["infographic"]["style"] == tuple(gp._INFOGRAPHIC_STYLE_MAP)
    assert _KIND_OPTIONS["report"]["report_format"] == tuple(gp._REPORT_FORMAT_MAP)


async def test_artifact_generate_exposes_new_option_params(mcp_list_tools) -> None:
    """The agent-facing tool schema exposes every new per-kind option parameter."""
    tools = await mcp_list_tools()
    schema = next(t for t in tools if t.name == "studio_generate").inputSchema
    properties = schema.get("properties", {})
    for param in (
        "video_format",
        "style",
        "style_prompt",
        "deck_format",
        "deck_length",
        "orientation",
        "detail",
        "map_kind",
    ):
        assert param in properties, f"studio_generate must expose {param!r}"


async def test_artifact_generate_option_params_expose_enums(mcp_list_tools) -> None:
    """Each finite-choice option param is typed ``Literal`` → the tool schema exposes a
    JSON-schema ``enum`` matching the neutral contract (acceptance criterion for #1666).

    The expected enum is read from the neutral authority, so a contract change not
    mirrored into the signature ``Literal`` fails here. ``style`` is a
    single union Literal, so its enum is the union across video+infographic; ``quantity``
    /``difficulty`` are shared by quiz+flashcards (identical today — assert the union so
    a future flashcards-specific set is still covered)."""
    tools = await mcp_list_tools()
    schema = next(t for t in tools if t.name == "studio_generate").inputSchema
    props = schema.get("properties", {})

    # Single-kind option params: enum == that kind's choice set.
    single_kind = {
        "report_format": "report",
        "audio_format": "audio",
        "audio_length": "audio",
        "video_format": "video",
        "deck_format": "slide-deck",
        "deck_length": "slide-deck",
        "orientation": "infographic",
        "detail": "infographic",
        "map_kind": "mind-map",
    }
    for param, kind in single_kind.items():
        assert _schema_enum(props[param]) == set(_KIND_OPTIONS[kind][param]), param

    # quantity/difficulty: shared by quiz+flashcards (union).
    for param in ("quantity", "difficulty"):
        expected = set(_KIND_OPTIONS["quiz"][param]) | set(_KIND_OPTIONS["flashcards"][param])
        assert _schema_enum(props[param]) == expected, param

    # style: single union Literal across video + infographic.
    expected_style = set(_KIND_OPTIONS["video"]["style"]) | set(
        _KIND_OPTIONS["infographic"]["style"]
    )
    assert _schema_enum(props["style"]) == expected_style


async def test_artifact_generate_free_text_params_have_no_enum(mcp_list_tools) -> None:
    """``style_prompt`` and ``language`` stay free text — NOT converted to ``Literal``.

    Uses the same nested-aware ``_schema_enum`` helper so an accidental conversion that
    hid an ``enum`` inside an ``anyOf`` branch would still be caught."""
    tools = await mcp_list_tools()
    schema = next(t for t in tools if t.name == "studio_generate").inputSchema
    props = schema.get("properties", {})
    assert _schema_enum(props["style_prompt"]) is None
    assert _schema_enum(props["language"]) is None


# ---------------------------------------------------------------------------
# studio_status (stateless poll)
# ---------------------------------------------------------------------------


async def test_artifact_status(mcp_call, mock_client) -> None:
    mock_client.artifacts.poll_status = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    result = await mcp_call("studio_status", {"notebook": NB_ID, "task_id": TASK_ID})
    assert result.structured_content["task_id"] == TASK_ID
    assert result.structured_content["is_complete"] is True
    assert result.structured_content["status"] == GenerationState.COMPLETED.value
    mock_client.artifacts.poll_status.assert_awaited_once_with(NB_ID, TASK_ID)


async def test_artifact_generate_then_status_poll_shape(mcp_call, mock_client) -> None:
    """The start→status poll loop: generate returns a task_id, status polls it."""
    mock_client.artifacts.generate_audio = AsyncMock(
        return_value=FakeStatus(task_id=TASK_ID, status=GenerationState.PENDING, url=None)
    )
    started = await mcp_call("studio_generate", {"notebook": NB_ID, "artifact_type": "audio"})
    task_id = started.structured_content["task_id"]
    assert task_id == TASK_ID

    mock_client.artifacts.poll_status = AsyncMock(
        return_value=FakeStatus(task_id=TASK_ID, status=GenerationState.COMPLETED)
    )
    polled = await mcp_call("studio_status", {"notebook": NB_ID, "task_id": task_id})
    assert polled.structured_content["is_complete"] is True


async def test_artifact_status_pending_url_is_provisional(mcp_call, mock_client) -> None:
    """F13: a still-pending artifact that already exposes a media url reports
    ``media_ready: false`` so an agent knows the url is provisional, not final."""
    mock_client.artifacts.poll_status = AsyncMock(
        return_value=FakeStatus(
            task_id=TASK_ID,
            status=GenerationState.PENDING,
            url="https://example.com/provisional.mp3",
        )
    )
    result = await mcp_call("studio_status", {"notebook": NB_ID, "task_id": TASK_ID})
    sc = result.structured_content
    assert sc["is_complete"] is False
    assert sc["media_ready"] is False
    # The url is flagged provisional, not dropped — callers already reading it keep it.
    assert sc["url"] == "https://example.com/provisional.mp3"


async def test_artifact_status_complete_is_media_ready(mcp_call, mock_client) -> None:
    """F13: a completed artifact reports ``media_ready: true``."""
    mock_client.artifacts.poll_status = AsyncMock(
        return_value=FakeStatus(task_id=TASK_ID, status=GenerationState.COMPLETED)
    )
    result = await mcp_call("studio_status", {"notebook": NB_ID, "task_id": TASK_ID})
    assert result.structured_content["media_ready"] is True


# ---------------------------------------------------------------------------
# studio_list item= surfaces generation_prompt (folds the removed studio_get_prompt)
# ---------------------------------------------------------------------------


async def test_studio_list_item_artifact_carries_generation_prompt(mcp_call, mock_client) -> None:
    """``studio_list(item=<artifact>)`` surfaces the artifact's ``generation_prompt`` —
    the single-item path that replaced the removed ``studio_get_prompt`` tool."""
    art = Artifact(
        id=_ART_FULL,
        title="Podcast 1",
        _artifact_type=ArtifactTypeCode.AUDIO.value,
        status=int(ArtifactStatus.COMPLETED),
        created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
        generation_prompt="Summarize the intro",
    )
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[art])
    result = await mcp_call("studio_list", {"notebook": NB_ID, "item": _ART_FULL})
    row = result.structured_content["items"][0]
    assert row["id"] == _ART_FULL
    assert row["generation_prompt"] == "Summarize the intro"


async def test_studio_list_item_artifact_prompt_none(mcp_call, mock_client) -> None:
    """``generation_prompt=None`` (artifact records no prompt, e.g. a note-backed mind
    map) is surfaced as ``None`` on the item path — a valid result, not an error."""
    art = Artifact(
        id=_ART_FULL,
        title="Podcast 1",
        _artifact_type=ArtifactTypeCode.AUDIO.value,
        status=int(ArtifactStatus.COMPLETED),
        created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
        generation_prompt=None,
    )
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[art])
    result = await mcp_call("studio_list", {"notebook": NB_ID, "item": _ART_FULL})
    row = result.structured_content["items"][0]
    assert row["generation_prompt"] is None


# ---------------------------------------------------------------------------
# studio_download
# ---------------------------------------------------------------------------


async def test_artifact_download_audio(mcp_call, mock_client, tmp_path) -> None:
    out = str(tmp_path / "out.mp3")
    mock_client.artifacts.list = AsyncMock(return_value=[_AUDIO_ARTIFACT])
    mock_client.artifacts.download_audio = AsyncMock(return_value=out)
    result = await mcp_call(
        "studio_download", {"notebook": NB_ID, "artifact_type": "audio", "path": out}
    )
    assert result.structured_content["notebook_id"] == NB_ID
    assert result.structured_content["outcome"] == "single_downloaded"
    assert result.structured_content["output_path"] == out
    mock_client.artifacts.download_audio.assert_awaited_once()


async def test_artifact_download_auth_error_is_typed_auth(mcp_call, mock_client, tmp_path) -> None:
    from notebooklm.exceptions import AuthError

    out = str(tmp_path / "out.mp3")
    mock_client.artifacts.list = AsyncMock(return_value=[_AUDIO_ARTIFACT])
    mock_client.artifacts.download_audio = AsyncMock(side_effect=AuthError("expired"))

    with pytest.raises(ToolError, match=r"^AUTH:"):
        await mcp_call(
            "studio_download", {"notebook": NB_ID, "artifact_type": "audio", "path": out}
        )


async def test_artifact_download_reports_size_bytes(mcp_call, mock_client, tmp_path) -> None:
    """F14: a stdio download echoes the on-disk ``size_bytes`` (the file was just
    written; ``os.path.getsize`` is free and previously thrown away)."""
    out = tmp_path / "out.mp3"

    async def _write(*_a: Any, **_k: Any) -> str:
        out.write_bytes(b"hello world")  # 11 bytes
        return str(out)

    mock_client.artifacts.list = AsyncMock(return_value=[_AUDIO_ARTIFACT])
    mock_client.artifacts.download_audio = AsyncMock(side_effect=_write)
    result = await mcp_call(
        "studio_download", {"notebook": NB_ID, "artifact_type": "audio", "path": str(out)}
    )
    assert result.structured_content["size_bytes"] == 11


async def test_artifact_download_by_artifact_ref_infers_type(
    mcp_call, mock_client, tmp_path
) -> None:
    """R3: an ``artifact`` name-or-id ref resolves to its type+id — no ``artifact_type``."""
    out = str(tmp_path / "out.mp3")
    mock_client.artifacts.list = AsyncMock(return_value=[_AUDIO_ARTIFACT])
    mock_client.artifacts.download_audio = AsyncMock(return_value=out)
    result = await mcp_call(
        "studio_download", {"notebook": NB_ID, "artifact": "Podcast", "path": out}
    )
    assert result.structured_content["outcome"] == "single_downloaded"
    # The audio downloader was selected purely from the resolved artifact's kind,
    # AND the resolved id (not latest-by-type) reached it — guards a regression to
    # latest-by-type that a bare assert_awaited_once() would miss.
    assert result.structured_content["artifact"]["id"] == "art1"
    assert mock_client.artifacts.download_audio.await_args.kwargs["artifact_id"] == "art1"


async def test_artifact_download_ref_and_type_together_is_validation(mcp_call, mock_client) -> None:
    """Passing both ``artifact`` and ``artifact_type`` is rejected (one addressing mode)."""
    mock_client.artifacts.list = AsyncMock(return_value=[_AUDIO_ARTIFACT])
    with pytest.raises(ToolError) as exc:
        await mcp_call(
            "studio_download",
            {"notebook": NB_ID, "artifact": "Podcast", "artifact_type": "audio"},
        )
    assert "not both" in str(exc.value)


async def test_artifact_download_ref_and_id_together_is_validation(mcp_call, mock_client) -> None:
    """Passing `artifact` alongside `artifact_id` is rejected (would silently drop the id)."""
    mock_client.artifacts.list = AsyncMock(return_value=[_AUDIO_ARTIFACT])
    with pytest.raises(ToolError) as exc:
        await mcp_call(
            "studio_download",
            {"notebook": NB_ID, "artifact": "Podcast", "artifact_id": "art1"},
        )
    assert "not both" in str(exc.value)


async def test_artifact_download_neither_ref_nor_type_is_validation(mcp_call, mock_client) -> None:
    """Omitting both ``artifact`` and ``artifact_type`` is rejected."""
    mock_client.artifacts.list = AsyncMock(return_value=[_AUDIO_ARTIFACT])
    with pytest.raises(ToolError) as exc:
        await mcp_call("studio_download", {"notebook": NB_ID})
    assert "artifact_type" in str(exc.value)


async def test_artifact_download_quiz_with_format(mcp_call, mock_client, tmp_path) -> None:
    out = str(tmp_path / "quiz.md")
    mock_client.artifacts.list = AsyncMock(return_value=[_QUIZ_ARTIFACT])
    mock_client.artifacts.download_quiz = AsyncMock(return_value=out)
    result = await mcp_call(
        "studio_download",
        {"notebook": NB_ID, "artifact_type": "quiz", "path": out, "output_format": "markdown"},
    )
    assert result.structured_content["outcome"] == "single_downloaded"
    # The format kwarg flows through to the bound download coroutine.
    assert mock_client.artifacts.download_quiz.await_args.kwargs.get("output_format") == "markdown"


async def test_artifact_download_unknown_type_is_validation_error(mcp_call, mock_client) -> None:
    """An unknown type is rejected by the registry-derived schema validator."""
    with pytest.raises(ToolError) as excinfo:
        await mcp_call(
            "studio_download", {"notebook": NB_ID, "artifact_type": "bogus", "path": "/tmp/x"}
        )
    assert "audio" in str(excinfo.value) and "flashcards" in str(excinfo.value)


async def test_artifact_download_bad_format_for_supported_type_is_validation(
    mcp_call, mock_client, tmp_path
) -> None:
    """A bad format is rejected by the registry-derived schema validator."""
    out = str(tmp_path / "quiz.json")
    mock_client.artifacts.list = AsyncMock(return_value=[_QUIZ_ARTIFACT])
    with pytest.raises(ToolError) as excinfo:
        await mcp_call(
            "studio_download",
            {"notebook": NB_ID, "artifact_type": "quiz", "path": out, "output_format": "bogus"},
        )
    assert "validation error" in str(excinfo.value)


async def test_artifact_download_bad_format_cross_validation_is_validation(
    mcp_call, mock_client, tmp_path
) -> None:
    """An in-union format value that is invalid for the specific type raises a runtime VALIDATION error."""
    out = str(tmp_path / "quiz.json")
    mock_client.artifacts.list = AsyncMock(return_value=[_QUIZ_ARTIFACT])
    with pytest.raises(ToolError) as excinfo:
        await mcp_call(
            "studio_download",
            {"notebook": NB_ID, "artifact_type": "quiz", "path": out, "output_format": "pdf"},
        )
    assert "VALIDATION" in str(excinfo.value)


async def test_artifact_download_format_for_unsupported_type_is_validation(
    mcp_call, mock_client, tmp_path
) -> None:
    """Supplying ``format`` for a type WITHOUT format choices errors (was silently dropped)."""
    out = str(tmp_path / "out.mp3")
    mock_client.artifacts.list = AsyncMock(return_value=[_AUDIO_ARTIFACT])
    mock_client.artifacts.download_audio = AsyncMock(return_value=out)
    with pytest.raises(ToolError) as excinfo:
        await mcp_call(
            "studio_download",
            {"notebook": NB_ID, "artifact_type": "audio", "path": out, "output_format": "pdf"},
        )
    assert "VALIDATION" in str(excinfo.value)
    mock_client.artifacts.download_audio.assert_not_called()


async def test_artifact_download_report_markdown_self_documenting(
    mcp_call, mock_client, tmp_path
) -> None:
    """report has no format axis → the rejection tells the caller to omit output_format."""
    out = str(tmp_path / "out.md")
    with pytest.raises(ToolError) as excinfo:
        await mcp_call(
            "studio_download",
            {
                "notebook": NB_ID,
                "artifact_type": "report",
                "path": out,
                "output_format": "markdown",
            },
        )
    msg = str(excinfo.value)
    assert "supported formats: default only" in msg
    assert "omit output_format" in msg


async def test_artifact_download_audio_pdf_self_documenting(
    mcp_call, mock_client, tmp_path
) -> None:
    """audio has no format axis → same self-documenting rejection (pdf is in-union but wrong-type)."""
    out = str(tmp_path / "out.mp3")
    mock_client.artifacts.download_audio = AsyncMock(return_value=out)
    with pytest.raises(ToolError) as excinfo:
        await mcp_call(
            "studio_download",
            {"notebook": NB_ID, "artifact_type": "audio", "path": out, "output_format": "pdf"},
        )
    msg = str(excinfo.value)
    assert "supported formats: default only" in msg
    assert "omit output_format" in msg
    mock_client.artifacts.download_audio.assert_not_called()


async def test_artifact_download_supported_type_invalid_format_lists_choices(
    mcp_call, mock_client, tmp_path
) -> None:
    """A type WITH a format axis still lists its allowed values on an invalid choice."""
    out = str(tmp_path / "quiz.json")
    mock_client.artifacts.list = AsyncMock(return_value=[_QUIZ_ARTIFACT])
    with pytest.raises(ToolError) as excinfo:
        await mcp_call(
            "studio_download",
            {"notebook": NB_ID, "artifact_type": "quiz", "path": out, "output_format": "pdf"},
        )
    msg = str(excinfo.value)
    assert "expected one of" in msg
    assert "json" in msg and "markdown" in msg and "html" in msg
    # The no-format-axis wording must NOT leak into a type that has a format axis.
    assert "supported formats: default only" not in msg


async def test_artifact_download_no_artifacts(mcp_call, mock_client, tmp_path) -> None:
    out = str(tmp_path / "out.mp3")
    mock_client.artifacts.list = AsyncMock(return_value=[])
    result = await mcp_call(
        "studio_download", {"notebook": NB_ID, "artifact_type": "audio", "path": out}
    )
    assert result.structured_content["outcome"] == "no_artifacts"


_AUDIO_ARTIFACT_1 = Artifact(
    id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    title="Podcast 1",
    _artifact_type=ArtifactTypeCode.AUDIO.value,
    status=int(ArtifactStatus.COMPLETED),
    created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
)
_AUDIO_ARTIFACT_2 = Artifact(
    id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
    title="Podcast 2",
    _artifact_type=ArtifactTypeCode.AUDIO.value,
    status=int(ArtifactStatus.COMPLETED),
    created_at=datetime(2024, 1, 2, tzinfo=timezone.utc),
)


async def test_artifact_download_by_full_id(mcp_call, mock_client, tmp_path) -> None:
    out = str(tmp_path / "out.mp3")
    mock_client.artifacts.list = AsyncMock(return_value=[_AUDIO_ARTIFACT_1, _AUDIO_ARTIFACT_2])
    mock_client.artifacts.download_audio = AsyncMock(return_value=out)
    result = await mcp_call(
        "studio_download",
        {
            "notebook": NB_ID,
            "artifact_type": "audio",
            "path": out,
            "artifact_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        },
    )
    assert result.structured_content["outcome"] == "single_downloaded"
    assert result.structured_content["artifact"]["id"] == "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    mock_client.artifacts.download_audio.assert_awaited_once_with(
        NB_ID, out, artifact_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    )


async def test_artifact_download_by_unique_prefix(mcp_call, mock_client, tmp_path) -> None:
    out = str(tmp_path / "out.mp3")
    mock_client.artifacts.list = AsyncMock(return_value=[_AUDIO_ARTIFACT_1, _AUDIO_ARTIFACT_2])
    mock_client.artifacts.download_audio = AsyncMock(return_value=out)
    result = await mcp_call(
        "studio_download",
        {
            "notebook": NB_ID,
            "artifact_type": "audio",
            "path": out,
            "artifact_id": "bbbbbbbb-bbbb",
        },
    )
    assert result.structured_content["outcome"] == "single_downloaded"
    assert result.structured_content["artifact"]["id"] == "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    mock_client.artifacts.download_audio.assert_awaited_once_with(
        NB_ID, out, artifact_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    )


async def test_artifact_download_by_id_not_found(mcp_call, mock_client, tmp_path) -> None:
    # A not-found ``artifact_id`` (a full UUID absent from the list) is a hard miss,
    # uniform with a not-found / ambiguous prefix — ``_resolve_artifact_id`` raises
    # before the download core's soft ERROR path, mirroring how a bad notebook id
    # surfaces (ToolError / NOT_FOUND).
    out = str(tmp_path / "out.mp3")
    mock_client.artifacts.list = AsyncMock(return_value=[_AUDIO_ARTIFACT_1, _AUDIO_ARTIFACT_2])
    with pytest.raises(ToolError) as excinfo:
        await mcp_call(
            "studio_download",
            {
                "notebook": NB_ID,
                "artifact_type": "audio",
                "path": out,
                "artifact_id": "cccccccc-cccc-cccc-cccc-cccccccccccc",
            },
        )
    assert "not found" in str(excinfo.value)
    mock_client.artifacts.download_audio.assert_not_called()


async def test_artifact_download_by_uppercase_full_id(mcp_call, mock_client, tmp_path) -> None:
    # An uppercase full UUID must still resolve: resolve_ref fast-paths it verbatim,
    # so _resolve_artifact_id case-insensitively matches it back to the list's
    # canonical (lowercase) id that select_artifact compares against.
    out = str(tmp_path / "out.mp3")
    mock_client.artifacts.list = AsyncMock(return_value=[_AUDIO_ARTIFACT_1, _AUDIO_ARTIFACT_2])
    mock_client.artifacts.download_audio = AsyncMock(return_value=out)
    result = await mcp_call(
        "studio_download",
        {
            "notebook": NB_ID,
            "artifact_type": "audio",
            "path": out,
            "artifact_id": "AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA",
        },
    )
    assert result.structured_content["outcome"] == "single_downloaded"
    assert result.structured_content["artifact"]["id"] == "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    mock_client.artifacts.download_audio.assert_awaited_once_with(
        NB_ID, out, artifact_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    )


async def test_artifact_download_by_id_ambiguous_prefix(mcp_call, mock_client, tmp_path) -> None:
    out = str(tmp_path / "out.mp3")
    art_same_1 = Artifact(
        id="cccccccc-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        title="Podcast A",
        _artifact_type=ArtifactTypeCode.AUDIO.value,
        status=int(ArtifactStatus.COMPLETED),
        created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
    )
    art_same_2 = Artifact(
        id="cccccccc-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        title="Podcast B",
        _artifact_type=ArtifactTypeCode.AUDIO.value,
        status=int(ArtifactStatus.COMPLETED),
        created_at=datetime(2024, 1, 2, tzinfo=timezone.utc),
    )
    mock_client.artifacts.list = AsyncMock(return_value=[art_same_1, art_same_2])
    with pytest.raises(ToolError) as excinfo:
        await mcp_call(
            "studio_download",
            {
                "notebook": NB_ID,
                "artifact_type": "audio",
                "path": out,
                "artifact_id": "cccccccc",
            },
        )
    assert "Ambiguous ID" in str(excinfo.value)
    mock_client.artifacts.download_audio.assert_not_called()


async def test_artifact_download_latest_preserved(mcp_call, mock_client, tmp_path) -> None:
    out = str(tmp_path / "out.mp3")
    mock_client.artifacts.list = AsyncMock(return_value=[_AUDIO_ARTIFACT_1, _AUDIO_ARTIFACT_2])
    mock_client.artifacts.download_audio = AsyncMock(return_value=out)
    result = await mcp_call(
        "studio_download",
        {
            "notebook": NB_ID,
            "artifact_type": "audio",
            "path": out,
        },
    )
    assert result.structured_content["outcome"] == "single_downloaded"
    assert result.structured_content["artifact"]["id"] == "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    mock_client.artifacts.download_audio.assert_awaited_once_with(
        NB_ID, out, artifact_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    )


# ---------------------------------------------------------------------------
# error projection
# ---------------------------------------------------------------------------


async def test_artifact_status_not_found_projects_tool_error(mcp_call, mock_client) -> None:
    def _raise(*_a: Any, **_k: Any) -> Any:
        raise ArtifactNotFoundError(TASK_ID)

    mock_client.artifacts.poll_status = AsyncMock(side_effect=_raise)
    with pytest.raises(ToolError) as excinfo:
        await mcp_call("studio_status", {"notebook": NB_ID, "task_id": TASK_ID})
    assert "NOT_FOUND" in str(excinfo.value)


async def test_artifact_list_notebook_not_found_projects_tool_error(mcp_call, mock_client) -> None:
    mock_client.notebooks.list = AsyncMock(return_value=[])
    with pytest.raises(ToolError) as excinfo:
        await mcp_call("studio_list", {"notebook": "No Such Notebook"})
    assert "NOT_FOUND" in str(excinfo.value)
    _ = NotebookNotFoundError  # imported for symmetry with sibling suites


# ---------------------------------------------------------------------------
# studio_rename
# ---------------------------------------------------------------------------

_ART_FULL = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"


async def test_artifact_rename_regular_typed_artifact(mcp_call, mock_client) -> None:
    """A regular artifact resolves via the typed ``Artifact`` list (NOT a dict) and
    routes to ``artifacts.rename``.

    Regression guard: the resolver must use attribute access (``a.id`` / ``a.title``)
    on the typed ``Artifact`` objects ``client.artifacts.list`` returns. The earlier
    dict-shaped helper would ``TypeError`` here. Resolving by a hex prefix exercises
    the id/prefix path against the typed list.
    """
    art = Artifact(
        id=_ART_FULL,
        title="Podcast 1",
        _artifact_type=ArtifactTypeCode.AUDIO.value,
        status=int(ArtifactStatus.COMPLETED),
        created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
    )
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[art])
    mock_client.mind_maps.list = AsyncMock(return_value=[])
    mock_client.artifacts.rename = AsyncMock()
    result = await mcp_call(
        "studio_rename",
        {"notebook": NB_ID, "item": "aaaaaaaa-aaaa", "new_title": "Renamed"},
    )
    assert result.structured_content == {
        "status": "renamed",
        "notebook_id": NB_ID,
        "item_id": _ART_FULL,
        "type": "audio",
        "new_title": "Renamed",
        "is_mind_map": False,
    }
    mock_client.artifacts.rename.assert_awaited_once_with(
        NB_ID, _ART_FULL, "Renamed", return_object=False
    )
    mock_client.mind_maps.rename.assert_not_called()


async def test_artifact_rename_interactive_mind_map_by_title(mcp_call, mock_client) -> None:
    """A mind map resolved by title routes through ``mind_maps.rename`` (is_mind_map true)."""
    mm_id = "mmmmmmmm-mmmm-mmmm-mmmm-mmmmmmmmmmmm"
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(
        return_value=[FakeArtifact(id=mm_id, title="My Map", kind=ArtifactType.MIND_MAP)]
    )
    mock_client.mind_maps.list = AsyncMock(
        return_value=[FakeMindMap(id=mm_id, kind=MindMapKind.INTERACTIVE)]
    )
    mock_client.mind_maps.rename = AsyncMock()
    result = await mcp_call(
        "studio_rename",
        {"notebook": NB_ID, "item": "My Map", "new_title": "Renamed Map"},
    )
    assert result.structured_content["is_mind_map"] is True
    assert result.structured_content["item_id"] == mm_id
    assert result.structured_content["type"] == "mind-map"
    mock_client.mind_maps.rename.assert_awaited_once()
    mock_client.artifacts.rename.assert_not_called()


async def test_artifact_rename_note_backed_mind_map_by_full_uuid(mcp_call, mock_client) -> None:
    """A note-backed mind map absent from the merged list still renames by full UUID:
    the cross-type resolve misses, the full-UUID carve-out routes to the artifact
    core, whose ``mind_maps.list`` probe finds it → ``mind_maps.rename`` with its kind."""
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[])
    mock_client.mind_maps.list = AsyncMock(
        return_value=[FakeMindMap(id=_ART_FULL, kind=MindMapKind.NOTE_BACKED)]
    )
    mock_client.mind_maps.rename = AsyncMock()
    result = await mcp_call(
        "studio_rename",
        {"notebook": NB_ID, "item": _ART_FULL, "new_title": "Renamed"},
    )
    assert result.structured_content["is_mind_map"] is True
    assert result.structured_content["item_id"] == _ART_FULL
    assert result.structured_content["type"] == "mind-map"
    mock_client.mind_maps.rename.assert_awaited_once()
    assert mock_client.mind_maps.rename.await_args.kwargs["kind"] == MindMapKind.NOTE_BACKED


async def test_artifact_rename_note_backed_mind_map_by_uppercase_full_uuid(
    mcp_call, mock_client
) -> None:
    """An UPPERCASE full UUID in the carve-out is normalized to canonical lowercase
    before delegating, so the artifact core's CASE-SENSITIVE ``mind_maps.list`` probe
    still finds the note-backed map. Regression: without the ``item.lower()`` the probe
    would miss and the tool would mislabel it ``type="unknown"`` / ``is_mind_map=False``."""
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[])
    mock_client.mind_maps.list = AsyncMock(
        return_value=[FakeMindMap(id=_ART_FULL, kind=MindMapKind.NOTE_BACKED)]
    )
    mock_client.mind_maps.rename = AsyncMock()
    result = await mcp_call(
        "studio_rename",
        {"notebook": NB_ID, "item": _ART_FULL.upper(), "new_title": "Renamed"},
    )
    assert result.structured_content["is_mind_map"] is True
    assert result.structured_content["type"] == "mind-map"
    # The echoed id is the canonical lowercase form, not the uppercase input.
    assert result.structured_content["item_id"] == _ART_FULL
    mock_client.mind_maps.rename.assert_awaited_once()


async def test_studio_rename_note_routes_to_note_rename(mcp_call, mock_client) -> None:
    """A resolved NOTE renames via the content-preserving note core (never the
    artifact rename RPC), returning ``type="note"`` / ``is_mind_map=False``."""
    mock_client.notes.list = AsyncMock(
        return_value=[FakeNote(id=_NOTE_ID, title="My Note", content="body")]
    )
    mock_client.artifacts.list = AsyncMock(return_value=[])
    mock_client.notes.get_or_none = AsyncMock(
        return_value=Note(id=_NOTE_ID, notebook_id=NB_ID, title="My Note", content="body")
    )
    mock_client.notes.update = AsyncMock()
    result = await mcp_call(
        "studio_rename",
        {"notebook": NB_ID, "item": _NOTE_ID, "new_title": "Renamed Note"},
    )
    assert result.structured_content == {
        "status": "renamed",
        "notebook_id": NB_ID,
        "item_id": _NOTE_ID,
        "type": "note",
        "new_title": "Renamed Note",
        "is_mind_map": False,
    }
    # Content-preserving: the update carries the existing body, only the title changes.
    mock_client.notes.update.assert_awaited_once_with(
        NB_ID, _NOTE_ID, content="body", title="Renamed Note"
    )
    mock_client.artifacts.rename.assert_not_called()


async def test_studio_rename_note_vanished_race_projects_not_found(mcp_call, mock_client) -> None:
    """A note resolved from the list but gone by the content-preserving ``get``
    (a concurrent delete won the race) projects NOT_FOUND, not a silent success.

    ``execute_note_rename`` returns ``found=False`` when ``get_or_none`` yields a
    non-``Note``; the tool maps that to a ``ToolError``/NOT_FOUND and never writes."""
    mock_client.notes.list = AsyncMock(
        return_value=[FakeNote(id=_NOTE_ID, title="My Note", content="body")]
    )
    mock_client.artifacts.list = AsyncMock(return_value=[])
    mock_client.notes.get_or_none = AsyncMock(return_value=None)
    mock_client.notes.update = AsyncMock()
    with pytest.raises(ToolError) as excinfo:
        await mcp_call(
            "studio_rename",
            {"notebook": NB_ID, "item": _NOTE_ID, "new_title": "Renamed Note"},
        )
    assert "NOT_FOUND" in str(excinfo.value)
    mock_client.notes.update.assert_not_called()
    mock_client.artifacts.rename.assert_not_called()


async def test_artifact_rename_not_found_projects_tool_error(mcp_call, mock_client) -> None:
    """A non-UUID (prefix/title) ref that matches no note or artifact projects
    NOT_FOUND (the cross-type resolver raises, ``mcp_errors`` maps to ``ToolError``)."""
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[])
    with pytest.raises(ToolError) as excinfo:
        await mcp_call(
            "studio_rename",
            {"notebook": NB_ID, "item": "No Such Artifact", "new_title": "X"},
        )
    assert "NOT_FOUND" in str(excinfo.value)
    mock_client.artifacts.rename.assert_not_called()
    # The tool layer asserts the wrapped ToolError/NOT_FOUND; the raw
    # NotFoundError is asserted at the resolver layer in test_resolve.py.


# ---------------------------------------------------------------------------
# studio_retry
# ---------------------------------------------------------------------------


async def test_artifact_retry_happy_path(mcp_call, mock_client) -> None:
    """A retry returns the kicked-off ``task_id`` (== artifact id) and new status."""
    mock_client.artifacts.retry_failed = AsyncMock(
        return_value=FakeStatus(task_id=_ART_FULL, status=GenerationState.IN_PROGRESS, url=None)
    )
    result = await mcp_call("studio_retry", {"notebook": NB_ID, "artifact": _ART_FULL})
    assert result.structured_content == {
        "notebook_id": NB_ID,
        "artifact_id": _ART_FULL,
        "task_id": _ART_FULL,
        "status": "in_progress",
    }
    # Full-UUID ref fast-paths: the resolver never lists artifacts.
    mock_client.artifacts.list.assert_not_called()
    mock_client.artifacts.retry_failed.assert_awaited_once_with(NB_ID, _ART_FULL)


async def test_artifact_retry_resolves_by_title(mcp_call, mock_client) -> None:
    """A title/prefix ref resolves to the artifact id before the retry call."""
    art = Artifact(
        id=_ART_FULL,
        title="Podcast 1",
        _artifact_type=ArtifactTypeCode.AUDIO.value,
        status=int(ArtifactStatus.FAILED),
        created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
    )
    mock_client.artifacts.list = AsyncMock(return_value=[art])
    mock_client.artifacts.retry_failed = AsyncMock(
        return_value=FakeStatus(task_id=_ART_FULL, status=GenerationState.IN_PROGRESS, url=None)
    )
    result = await mcp_call("studio_retry", {"notebook": NB_ID, "artifact": "Podcast 1"})
    assert result.structured_content["artifact_id"] == _ART_FULL
    assert result.structured_content["task_id"] == _ART_FULL
    mock_client.artifacts.retry_failed.assert_awaited_once_with(NB_ID, _ART_FULL)


async def test_artifact_retry_not_found_projects_tool_error(mcp_call, mock_client) -> None:
    """A prefix/title that matches no artifact projects NOT_FOUND at resolve time."""
    mock_client.artifacts.list = AsyncMock(return_value=[])
    mock_client.artifacts.retry_failed = AsyncMock()
    with pytest.raises(ToolError) as excinfo:
        await mcp_call("studio_retry", {"notebook": NB_ID, "artifact": "No Such Artifact"})
    assert "NOT_FOUND" in str(excinfo.value)
    mock_client.artifacts.retry_failed.assert_not_called()


async def test_artifact_retry_refusal_projects_tool_error(mcp_call, mock_client) -> None:
    """A synchronous client refusal (rate limit / quota) surfaces as a ToolError."""

    def _raise(*_a: Any, **_k: Any) -> Any:
        raise RateLimitError("quota exceeded")

    mock_client.artifacts.retry_failed = AsyncMock(side_effect=_raise)
    with pytest.raises(ToolError):
        await mcp_call("studio_retry", {"notebook": NB_ID, "artifact": _ART_FULL})


async def test_artifact_retry_completed_gives_actionable_error(mcp_call, mock_client) -> None:
    """F15: retrying a completed (non-failed) artifact turns the generic
    'Retry generation is unavailable' refusal into an actionable error naming the
    current status and pointing at studio_generate."""
    art = Artifact(
        id=_ART_FULL,
        title="Podcast 1",
        _artifact_type=ArtifactTypeCode.AUDIO.value,
        status=int(ArtifactStatus.COMPLETED),
        created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
    )
    mock_client.artifacts.retry_failed = AsyncMock(
        side_effect=ArtifactFeatureUnavailableError("retry")
    )
    mock_client.artifacts.lookup = AsyncMock(
        return_value=ArtifactLookup(ArtifactLookupStatus.FOUND, artifact=art)
    )
    with pytest.raises(ToolError) as excinfo:
        await mcp_call("studio_retry", {"notebook": NB_ID, "artifact": _ART_FULL})
    msg = str(excinfo.value)
    assert "completed" in msg  # names the current status
    assert "studio_generate" in msg  # actionable next step
    assert "Retry generation is unavailable" not in msg  # not the generic text


@pytest.mark.parametrize(
    "refusal",
    [
        pytest.param(ClientError("denied", rpc_code=7), id="permission_denied"),
        pytest.param(RPCError("unavailable", rpc_code=14), id="unavailable"),
        pytest.param(ClientError("gone", rpc_code=5), id="not_found"),
    ],
)
async def test_artifact_retry_preserves_non_state_refusals(mcp_call, mock_client, refusal) -> None:
    """#2188: only a wrong-STATE refusal may be relabelled "artifact is not failed".

    A bare ``[7]`` PERMISSION_DENIED decodes to ``ClientError`` and ``[14]``
    UNAVAILABLE to a plain ``RPCError`` — neither is caught by the typed
    exclusions, so without a status check both would be rewritten into a
    validation error, handing the caller the wrong category AND the wrong
    recovery advice.
    """
    art = Artifact(
        id=_ART_FULL,
        title="Podcast 1",
        _artifact_type=ArtifactTypeCode.AUDIO.value,
        status=int(ArtifactStatus.COMPLETED),
        created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
    )
    mock_client.artifacts.retry_failed = AsyncMock(side_effect=refusal)
    mock_client.artifacts.lookup = AsyncMock(
        return_value=ArtifactLookup(ArtifactLookupStatus.FOUND, artifact=art)
    )

    with pytest.raises(ToolError) as excinfo:
        await mcp_call("studio_retry", {"notebook": NB_ID, "artifact": _ART_FULL})

    assert "artifact is not failed" not in str(excinfo.value)


@pytest.mark.parametrize("code", [3, 9])
async def test_artifact_retry_state_refusal_with_status_is_enriched(
    mcp_call, mock_client, code
) -> None:
    """A status-tagged state refusal still gets the actionable message (#2188).

    INVALID_ARGUMENT / FAILED_PRECONDITION are the shapes that can plausibly
    mean "wrong state", so the #1924 F15 enrichment must survive them — that is
    the whole reason the catch was widened past ``ArtifactFeatureUnavailableError``.
    """
    art = Artifact(
        id=_ART_FULL,
        title="Podcast 1",
        _artifact_type=ArtifactTypeCode.AUDIO.value,
        status=int(ArtifactStatus.COMPLETED),
        created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
    )
    mock_client.artifacts.retry_failed = AsyncMock(side_effect=RPCError("rejected", rpc_code=code))
    mock_client.artifacts.lookup = AsyncMock(
        return_value=ArtifactLookup(ArtifactLookupStatus.FOUND, artifact=art)
    )

    with pytest.raises(ToolError) as excinfo:
        await mcp_call("studio_retry", {"notebook": NB_ID, "artifact": _ART_FULL})

    msg = str(excinfo.value)
    assert "completed" in msg
    assert "studio_generate" in msg


async def test_artifact_retry_refusal_on_failed_reraises_generic(mcp_call, mock_client) -> None:
    """F15 guard: when the artifact IS failed (or vanished) the refusal doesn't fit the
    'not failed' story, so the original generic error is re-raised unchanged."""
    art = Artifact(
        id=_ART_FULL,
        title="Podcast 1",
        _artifact_type=ArtifactTypeCode.AUDIO.value,
        status=int(ArtifactStatus.FAILED),
        created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
    )
    mock_client.artifacts.retry_failed = AsyncMock(
        side_effect=ArtifactFeatureUnavailableError("retry")
    )
    mock_client.artifacts.lookup = AsyncMock(
        return_value=ArtifactLookup(ArtifactLookupStatus.FOUND, artifact=art)
    )
    with pytest.raises(ToolError) as excinfo:
        await mcp_call("studio_retry", {"notebook": NB_ID, "artifact": _ART_FULL})
    assert "Retry generation is unavailable" in str(excinfo.value)


async def test_artifact_retry_unconfirmed_error_bypasses_state_enrichment(
    mcp_call, mock_client
) -> None:
    error = mark_unconfirmed(ArtifactFeatureUnavailableError("retry"))
    mock_client.artifacts.retry_failed = AsyncMock(side_effect=error)
    mock_client.artifacts.lookup = AsyncMock(side_effect=NetworkError("readback lost"))

    with pytest.raises(ToolError) as excinfo:
        await mcp_call("studio_retry", {"notebook": NB_ID, "artifact": _ART_FULL})

    message = str(excinfo.value)
    assert "unconfirmed=true" in message
    assert "retriable=false" in message
    mock_client.artifacts.lookup.assert_not_called()


async def test_artifact_retry_happy_path_skips_state_check(mcp_call, mock_client) -> None:
    """F15: the happy path must not pay for the extra lookup state read."""
    mock_client.artifacts.retry_failed = AsyncMock(
        return_value=FakeStatus(task_id=_ART_FULL, status=GenerationState.IN_PROGRESS, url=None)
    )
    mock_client.artifacts.lookup = AsyncMock()
    result = await mcp_call("studio_retry", {"notebook": NB_ID, "artifact": _ART_FULL})
    assert result.structured_content["status"] == "in_progress"
    mock_client.artifacts.lookup.assert_not_called()


# ---------------------------------------------------------------------------
# studio_delete
# ---------------------------------------------------------------------------


async def test_studio_delete_confirm_false_preview_shape(mcp_call, mock_client) -> None:
    """``confirm=False`` returns a ``delete_studio_item`` preview and does NOT delete."""
    art = _completed_artifact(_ART_FULL, "Podcast 1")
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[art])
    mock_client.artifacts.delete = AsyncMock()
    result = await mcp_call(
        "studio_delete",
        {"notebook": NB_ID, "item": "aaaaaaaa-aaaa"},
    )
    assert result.structured_content["status"] == "needs_confirmation"
    preview = result.structured_content["preview"]
    assert preview == {
        "action": "delete_studio_item",
        "notebook_id": NB_ID,
        "item_id": _ART_FULL,
        "type": "audio",
        "title": "Podcast 1",
    }
    mock_client.artifacts.delete.assert_not_called()
    mock_client.notes.delete.assert_not_called()


async def test_studio_delete_preview_shows_the_resolved_title(mcp_call, mock_client) -> None:
    """A tiered-matcher hit previews the REAL item and title (issue #2476)."""
    art = _completed_artifact(_ART_FULL, "İstanbul notları")
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[art])
    mock_client.artifacts.delete = AsyncMock()
    result = await mcp_call("studio_delete", {"notebook": NB_ID, "item": "istanbul"})
    assert result.structured_content == {
        "status": "needs_confirmation",
        "preview": {
            "action": "delete_studio_item",
            "notebook_id": NB_ID,
            "item_id": _ART_FULL,
            "type": "audio",
            "title": "İstanbul notları",
        },
    }
    batch = await mcp_call("studio_delete", {"notebook": NB_ID, "items": ["istanbul"]})
    assert batch.structured_content["preview"]["items"] == [
        {"item_id": _ART_FULL, "type": "audio", "title": "İstanbul notları"}
    ]
    mock_client.artifacts.delete.assert_not_called()


async def test_studio_delete_preview_canonical_target_survives_title_replacement(
    mcp_call, mock_client
) -> None:
    original = _completed_artifact(_ART_FULL, "Podcast")
    replacement = _completed_artifact("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb", "Podcast")
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[original])
    mock_client.mind_maps.list_note_backed = AsyncMock(return_value=[])
    mock_client.artifacts.delete = AsyncMock()

    preview = await mcp_call("studio_delete", {"notebook": NB_ID, "item": "Podcast"})
    assert preview.structured_content["preview"]["item_id"] == _ART_FULL
    mock_client.artifacts.list.return_value = [replacement]

    confirmed = await mcp_call(
        "studio_delete", {"notebook": NB_ID, "item": _ART_FULL, "confirm": True}
    )
    assert confirmed.structured_content["item_id"] == _ART_FULL
    assert "deprecation" not in confirmed.structured_content
    mock_client.artifacts.delete.assert_awaited_once_with(NB_ID, _ART_FULL)


async def test_studio_delete_note_routes_to_note_delete(mcp_call, mock_client) -> None:
    """A resolved NOTE deletes via the note core (never the artifact delete RPC)."""
    mock_client.notes.list = AsyncMock(
        return_value=[FakeNote(id=_NOTE_ID, title="My Note", content="body")]
    )
    mock_client.artifacts.list = AsyncMock(return_value=[])
    mock_client.notes.delete = AsyncMock()
    mock_client.artifacts.delete = AsyncMock()
    result = await mcp_call(
        "studio_delete",
        {"notebook": NB_ID, "item": _NOTE_ID, "confirm": True},
    )
    assert result.structured_content == {
        "status": "deleted",
        "notebook_id": NB_ID,
        "item_id": _NOTE_ID,
        "type": "note",
        "was_note_backed": False,
    }
    mock_client.notes.delete.assert_awaited_once_with(NB_ID, _NOTE_ID)
    mock_client.artifacts.delete.assert_not_called()


async def test_studio_delete_artifact_routes_to_artifact_delete(mcp_call, mock_client) -> None:
    """A resolved ARTIFACT deletes via the artifact delete core (was_note_backed false)."""
    art = _completed_artifact(_ART_FULL, "Podcast 1")
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[art])
    mock_client.mind_maps.list_note_backed = AsyncMock(return_value=[])
    mock_client.artifacts.delete = AsyncMock()
    result = await mcp_call(
        "studio_delete",
        {"notebook": NB_ID, "item": "aaaaaaaa-aaaa", "confirm": True},
    )
    assert result.structured_content == {
        "status": "deleted",
        "notebook_id": NB_ID,
        "item_id": _ART_FULL,
        "type": "audio",
        "was_note_backed": False,
        "deprecation": (
            "Using a name or partial id on a confirmed MCP mutation is deprecated; "
            "pass the canonical notebook and target ids returned by the confirmation preview. "
            "Confirmed calls using names or partial ids will be rejected in v1.0."
        ),
    }
    mock_client.artifacts.delete.assert_awaited_once_with(NB_ID, _ART_FULL)
    mock_client.notes.delete.assert_not_called()


async def test_studio_delete_note_backed_mind_map_by_title(mcp_call, mock_client) -> None:
    """A note-backed mind map resolved by title routes through the artifact delete
    core, which clears it via ``notes.delete`` (was_note_backed true)."""
    mm_id = "mmmmmmmm-mmmm-mmmm-mmmm-mmmmmmmmmmmm"
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(
        return_value=[FakeArtifact(id=mm_id, title="My Map", kind=ArtifactType.MIND_MAP)]
    )
    mock_client.mind_maps.list_note_backed = AsyncMock(return_value=[FakeMindMap(id=mm_id)])
    mock_client.notes.delete = AsyncMock()
    mock_client.artifacts.delete = AsyncMock()
    result = await mcp_call(
        "studio_delete",
        {"notebook": NB_ID, "item": "My Map", "confirm": True},
    )
    assert result.structured_content["was_note_backed"] is True
    assert result.structured_content["item_id"] == mm_id
    assert result.structured_content["type"] == "mind-map"
    mock_client.notes.delete.assert_awaited_once_with(NB_ID, mm_id)
    mock_client.artifacts.delete.assert_not_called()


async def test_studio_delete_note_backed_mind_map_by_uppercase_full_uuid(
    mcp_call, mock_client
) -> None:
    """An UPPERCASE full UUID in the delete carve-out is normalized to canonical
    lowercase before delegating, so the core's CASE-SENSITIVE ``list_note_backed``
    probe still finds the note-backed map and clears it via ``notes.delete``.
    Mirrors the studio_rename uppercase carve-out fix; regression: without the
    ``item.lower()`` the probe would miss → ``was_note_backed=False`` / ``unknown``."""
    mm_id = "dddddddd-dddd-dddd-dddd-dddddddddddd"
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[])
    mock_client.mind_maps.list_note_backed = AsyncMock(return_value=[FakeMindMap(id=mm_id)])
    mock_client.notes.delete = AsyncMock()
    mock_client.artifacts.delete = AsyncMock()
    result = await mcp_call(
        "studio_delete",
        {"notebook": NB_ID, "item": mm_id.upper(), "confirm": True},
    )
    assert result.structured_content["was_note_backed"] is True
    assert result.structured_content["type"] == "mind-map"
    # The echoed id + the core call use the canonical lowercase form, not the input.
    assert result.structured_content["item_id"] == mm_id
    mock_client.notes.delete.assert_awaited_once_with(NB_ID, mm_id)


async def test_artifact_delete_absent_full_uuid_is_idempotent(mcp_call, mock_client) -> None:
    """Deleting an already-absent full UUID is a no-error no-op: the merged list
    holds neither a note nor an artifact for it, so the full-UUID carve-out routes
    to ``artifacts.delete`` (idempotent on missing) without raising."""
    absent = "cccccccc-cccc-cccc-cccc-cccccccccccc"
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[])
    mock_client.mind_maps.list_note_backed = AsyncMock(return_value=[])
    mock_client.artifacts.delete = AsyncMock()
    result = await mcp_call(
        "studio_delete",
        {"notebook": NB_ID, "item": absent, "confirm": True},
    )
    assert result.structured_content == {
        "status": "deleted",
        "notebook_id": NB_ID,
        "item_id": absent,
        "type": "unknown",
        "was_note_backed": False,
    }
    mock_client.artifacts.delete.assert_awaited_once_with(NB_ID, absent)
    mock_client.notes.delete.assert_not_called()


async def test_studio_delete_full_uuid_never_matches_a_note_title(mcp_call, mock_client) -> None:
    """A full UUID is an id-only ref: it must NOT match a note whose *title* happens
    to be that UUID. Otherwise the absent-full-UUID idempotent no-op would instead
    delete the title-collision note (data loss). It routes to the artifact path."""
    uuid_titled_note = "cccccccc-cccc-cccc-cccc-cccccccccccc"
    mock_client.notes.list = AsyncMock(
        return_value=[FakeNote(id=_NOTE_ID, title=uuid_titled_note, content="body")]
    )
    mock_client.artifacts.list = AsyncMock(return_value=[])
    mock_client.mind_maps.list_note_backed = AsyncMock(return_value=[])
    mock_client.artifacts.delete = AsyncMock()
    result = await mcp_call(
        "studio_delete",
        {"notebook": NB_ID, "item": uuid_titled_note, "confirm": True},
    )
    # Routed to the artifact path (idempotent no-op), NOT the note delete.
    assert result.structured_content["type"] == "unknown"
    mock_client.notes.delete.assert_not_called()
    mock_client.artifacts.delete.assert_awaited_once_with(NB_ID, uuid_titled_note)


async def test_artifact_delete_absent_prefix_projects_tool_error(mcp_call, mock_client) -> None:
    """An absent prefix/title raises NOT_FOUND (never reaching a delete core) —
    distinct from the idempotent absent-full-UUID case above."""
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[])
    mock_client.artifacts.delete = AsyncMock()
    with pytest.raises(ToolError) as excinfo:
        await mcp_call(
            "studio_delete",
            {"notebook": NB_ID, "item": "No Such Artifact", "confirm": True},
        )
    assert "NOT_FOUND" in str(excinfo.value)
    mock_client.artifacts.delete.assert_not_called()
    mock_client.notes.delete.assert_not_called()


# --------------------------------------------------------------------------- #
# Strict IDs-only mode (NOTEBOOKLM_MCP_STRICT_IDS=1) — issue #1808
#
# The studio `item` resolver (resolve_studio_item) and studio_download's explicit
# `artifact_id` are additional artifact/note reference paths that must honor strict
# mode too — a title/prefix is rejected BEFORE the merged studio list is fetched.
# --------------------------------------------------------------------------- #
@pytest.fixture
def _strict_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOTEBOOKLM_MCP_STRICT_IDS", "1")


async def test_strict_studio_list_item_title_rejected_without_listing(
    _strict_ids, mcp_call, mock_client
) -> None:
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[])
    with pytest.raises(ToolError) as excinfo:
        await mcp_call("studio_list", {"notebook": NB_ID, "item": "My Podcast"})
    assert "NOTEBOOKLM_MCP_STRICT_IDS" in str(excinfo.value)
    mock_client.notes.list.assert_not_called()
    mock_client.artifacts.list.assert_not_called()


async def test_strict_studio_delete_title_rejected_without_listing(
    _strict_ids, mcp_call, mock_client
) -> None:
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[])
    with pytest.raises(ToolError) as excinfo:
        await mcp_call("studio_delete", {"notebook": NB_ID, "item": "My Podcast", "confirm": True})
    assert "NOTEBOOKLM_MCP_STRICT_IDS" in str(excinfo.value)
    mock_client.notes.list.assert_not_called()
    mock_client.artifacts.list.assert_not_called()


async def test_strict_studio_delete_parent_name_rejected_before_item_lists(
    _strict_ids, mcp_call, mock_client
) -> None:
    mock_client.artifacts.delete = AsyncMock()
    with pytest.raises(ToolError, match="NOTEBOOKLM_MCP_STRICT_IDS"):
        await mcp_call(
            "studio_delete", {"notebook": "Notebook", "item": _ART_FULL, "confirm": True}
        )
    mock_client.notebooks.list.assert_not_called()
    mock_client.notes.list.assert_not_called()
    mock_client.artifacts.list.assert_not_called()
    mock_client.artifacts.delete.assert_not_called()


async def test_strict_studio_rename_title_rejected_without_listing(
    _strict_ids, mcp_call, mock_client
) -> None:
    mock_client.notes.list = AsyncMock(return_value=[])
    mock_client.artifacts.list = AsyncMock(return_value=[])
    with pytest.raises(ToolError) as excinfo:
        await mcp_call("studio_rename", {"notebook": NB_ID, "item": "My Podcast", "new_title": "X"})
    assert "NOTEBOOKLM_MCP_STRICT_IDS" in str(excinfo.value)
    mock_client.notes.list.assert_not_called()
    mock_client.artifacts.list.assert_not_called()


async def test_strict_studio_download_prefix_artifact_id_rejected(
    _strict_ids, mcp_call, mock_client, tmp_path
) -> None:
    """A short `artifact_id` prefix on the explicit path is rejected before listing."""
    mock_client.artifacts.list = AsyncMock(return_value=[_AUDIO_ARTIFACT])
    with pytest.raises(ToolError) as excinfo:
        await mcp_call(
            "studio_download",
            {
                "notebook": NB_ID,
                "artifact_type": "audio",
                "artifact_id": "abc123",
                "path": str(tmp_path / "o.mp3"),
            },
        )
    assert "NOTEBOOKLM_MCP_STRICT_IDS" in str(excinfo.value)
    mock_client.artifacts.list.assert_not_called()


async def test_comic_generation_and_revision(mcp_call, mock_client):
    from notebooklm import ComicLength, ComicStyle

    api = mock_client.artifacts
    api.generate_comic = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    await mcp_call(
        "studio_generate",
        {
            "notebook": NB_ID,
            "artifact_type": "comic",
            "comic_style": "watercolor",
            "comic_length": "one-page",
            "orientation": "portrait",
        },
    )
    options = api.generate_comic.await_args.kwargs
    assert options["style"] is ComicStyle.WATERCOLOR
    assert options["length"] is ComicLength.ONE_PAGE and options["portrait"] is True
    api.revise_comic = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    await mcp_call(
        "studio_revise_comic",
        {"notebook": NB_ID, "artifact": _ART_FULL, "page_index": 0, "prompt": "add a tree"},
    )
    api.revise_comic.assert_awaited_once_with(NB_ID, _ART_FULL, 0, "add a tree")


async def test_immersive_show_and_preview(mcp_call, mock_client):
    from notebooklm import ImmersivePreview, ImmersiveShow

    api = mock_client.artifacts
    api.suggest_immersive_shows = AsyncMock(return_value=[ImmersiveShow("show", "test")])
    api.generate_immersive_preview = AsyncMock(
        return_value=ImmersivePreview(b"IDs", "audio/mpeg", 23)
    )
    source = "12345678-1234-1234-1234-123456789abc"
    result = await mcp_call("studio_immersive_audio", {"notebook": NB_ID, "source_ids": source})
    api.suggest_immersive_shows.assert_awaited_once_with(NB_ID, [source], "en")
    assert result.structured_content["shows"][0]["premise"] == "test"
    api.generate_immersive_preview.assert_not_called()
    result = await mcp_call(
        "studio_immersive_audio", {"notebook": NB_ID, "preview_premise": "test"}
    )
    assert result.structured_content["audio_base64"] == "SURz"
    api.generate_audio = AsyncMock(return_value=FakeStatus(task_id=TASK_ID))
    await mcp_call(
        "studio_generate",
        {
            "notebook": NB_ID,
            "artifact_type": "audio",
            "audio_format": "immersive",
            "duration_minutes": 10,
        },
    )
    assert api.generate_audio.await_args.kwargs["duration_minutes"] == 10


async def test_immersive_preview_rejects_bad_language_before_rpc(mcp_call, mock_client):
    preview = mock_client.artifacts.generate_immersive_preview = AsyncMock()
    with pytest.raises(ToolError, match="VALIDATION"):
        await mcp_call(
            "studio_immersive_audio",
            {"notebook": NB_ID, "language": "klingon", "preview_premise": "test"},
        )
    preview.assert_not_called()


async def test_comic_rejects_square_orientation(mcp_call, mock_client):
    with pytest.raises(ToolError, match="orientation must be landscape or portrait"):
        await mcp_call(
            "studio_generate",
            {"notebook": NB_ID, "artifact_type": "comic", "orientation": "square"},
        )
