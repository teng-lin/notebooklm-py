"""Video Overview "Review producer notes" support (web UI capture 2026-11-28).

Covers the wire encoding of the review flag on ``CREATE_ARTIFACT`` (alone and
composed with ``later``), the ``PROCEED_PRODUCER_NOTES`` (``hRBcub``) request
with and without feedback, decoding the notes from a scrubbed ``LIST_ARTIFACTS``
row, the poll loop's early return on ``PENDING_REVIEW``, and the Android
backend's explicit refusal. Evidence: ``docs/android/producer-notes-evidence.md``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from notebooklm._app.generation_requests import VideoGenerationRequest, build_generation_request
from notebooklm._artifact import creation as raw
from notebooklm._artifact.creation_normalized import NormalizedVideo
from notebooklm._artifact.creation_policy import WEB_CREATION_POLICY, normalize_creation
from notebooklm._artifact.polling import ArtifactPollingService
from notebooklm._web.artifact.generation import ArtifactGenerationService
from notebooklm._web.params.artifacts import (
    _artifact_client_options,
    build_proceed_producer_notes_params,
)
from notebooklm._web.params.creation import encode_creation
from notebooklm._web.rows.artifacts import ArtifactRow, decode_artifact, wrap_single_artifact_row
from notebooklm._web.wire.encoder import encode_rpc_request
from notebooklm.exceptions import ArtifactFeatureUnavailableError, ValidationError
from notebooklm.rpc import RPCMethod
from notebooklm.types import (
    Artifact,
    GenerationState,
    GenerationStatus,
    ProducerNotes,
    VideoFormat,
    VideoStyle,
)

_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "producer_notes"


def _notes_ready_row() -> list[Any]:
    return json.loads((_FIXTURE / "notes_ready_row.json").read_text(encoding="utf-8"))


def _video_params(**overrides: Any) -> list[Any]:
    request = raw.VideoCreationRequest(
        notebook_id="SCRUBBED_NB_001",
        source_ids=("SCRUBBED_SRC_001",),
        language="en",
        instructions="Scrubbed focus",
        video_format=overrides.pop("video_format", VideoFormat.SHORT),
        video_style=None,
        style_prompt=None,
        **overrides,
    )
    params, label = encode_creation(normalize_creation(request, WEB_CREATION_POLICY))
    assert label == "video"
    return params


# ---------------------------------------------------------------------------
# CREATE_ARTIFACT with review
# ---------------------------------------------------------------------------


def test_review_notes_sets_params_slot_5_as_observed() -> None:
    """Observed: ``[opts, nb, descriptor, null, null, [1]]`` for a Short video."""
    params = _video_params(review_notes=True)

    assert len(params) == 6
    assert params[0] == _artifact_client_options()
    assert params[1] == "SCRUBBED_NB_001"
    assert params[3:] == [None, None, [1]]
    # The descriptor is untouched by the flag: type 3 with the video config at [8].
    descriptor = params[2]
    assert descriptor[2] == 3
    assert descriptor[8] == [
        None,
        None,
        [[["SCRUBBED_SRC_001"]], "en", "Scrubbed focus", None, VideoFormat.SHORT.value, 1],
    ]
    encoded = encode_rpc_request(RPCMethod.CREATE_ARTIFACT, params)
    assert encoded[0][0][0] == "R7cb6c"
    assert encoded[0][0][1].endswith(",null,null,[1]]")


def test_review_notes_composes_with_later_at_slots_5_and_6() -> None:
    """Inferred composition: review at [5], deferred flag at [6]."""
    params = _video_params(review_notes=True, later=True)

    assert params[3:] == [None, None, [1], [True]]


def test_later_alone_keeps_its_historical_shape() -> None:
    params = _video_params(later=True)

    assert params[3:] == [None, None, None, [True]]


def test_without_review_or_later_no_trailing_slots_are_sent() -> None:
    assert len(_video_params()) == 3


def test_normalized_video_carries_the_review_flag() -> None:
    request = raw.VideoCreationRequest(
        "nb", ("src",), "en", None, VideoFormat.EXPLAINER, None, None, review_notes=True
    )
    normalized = normalize_creation(request, WEB_CREATION_POLICY)
    assert isinstance(normalized, NormalizedVideo)
    assert normalized.review_notes is True


def test_app_request_rejects_review_notes_for_cinematic_and_other_kinds() -> None:
    with pytest.raises(ValidationError, match="not supported for cinematic video"):
        VideoGenerationRequest(
            notebook_id="nb", video_format=VideoFormat.CINEMATIC, review_notes=True
        )
    with pytest.raises(ValidationError, match="not supported for cinematic-video"):
        build_generation_request("cinematic-video", notebook_id="nb", review_notes=True)
    with pytest.raises(ValidationError, match="not supported for audio"):
        build_generation_request("audio", notebook_id="nb", review_notes=True)
    with pytest.raises(ValidationError, match="review_notes must be a bool"):
        VideoGenerationRequest(notebook_id="nb", review_notes="yes")  # type: ignore[arg-type]


def test_app_request_builder_threads_review_notes_for_video() -> None:
    request = build_generation_request(
        "video",
        notebook_id="nb",
        review_notes=True,
        option_values={"video_format": "short", "style": None},
    )
    assert isinstance(request, VideoGenerationRequest)
    assert request.review_notes is True
    assert request.video_format is VideoFormat.SHORT
    assert request.video_style is VideoStyle.AUTO_SELECT


# ---------------------------------------------------------------------------
# PROCEED_PRODUCER_NOTES (hRBcub)
# ---------------------------------------------------------------------------


def test_proceed_params_with_feedback_match_the_capture() -> None:
    params = build_proceed_producer_notes_params("SCRUBBED_ARTIFACT_001", "Scrubbed feedback")

    assert params == [
        _artifact_client_options(),
        "SCRUBBED_ARTIFACT_001",
        None,
        [["Scrubbed feedback"]],
    ]
    encoded = encode_rpc_request(RPCMethod.PROCEED_PRODUCER_NOTES, params)
    assert encoded == [
        [
            [
                "hRBcub",
                json.dumps(params, separators=(",", ":")),
                None,
                "generic",
            ]
        ]
    ]


@pytest.mark.parametrize("feedback", [None, ""])
def test_proceed_params_without_feedback_send_a_null_slot(feedback: str | None) -> None:
    """Inferred: no feedback leaves the (trailing) feedback slot null."""
    assert build_proceed_producer_notes_params("SCRUBBED_ARTIFACT_001", feedback) == [
        _artifact_client_options(),
        "SCRUBBED_ARTIFACT_001",
        None,
        None,
    ]


class _FakeRpc:
    def __init__(self, result: Any) -> None:
        self.result = result
        self.calls: list[tuple[RPCMethod, list[Any], dict[str, Any]]] = []

    async def rpc_call(self, method, params, source_path="/", **kwargs):  # noqa: ANN001
        journal_entry = kwargs.pop("journal_entry", None)
        if journal_entry is not None:
            journal_entry.mark_dispatched()
        self.calls.append((method, params, {"source_path": source_path, **kwargs}))
        return self.result


class _NoNotebooks:
    async def get_source_ids(self, notebook_id: str) -> list[str]:  # pragma: no cover
        raise AssertionError("proceed must not resolve sources")


def _proceeded_row() -> list[Any]:
    """The captured proceed response: status 2, notes slots cleared."""
    row = _notes_ready_row()
    row[4] = 2
    row[30] = None
    row[31] = None
    return row


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapped", [True, False], ids=["row-envelope", "bare-row"])
async def test_proceed_decodes_the_resumed_row(wrapped: bool) -> None:
    row = _proceeded_row()
    rpc = _FakeRpc([row] if wrapped else row)
    service = ArtifactGenerationService(rpc=rpc, notebooks=_NoNotebooks(), note_service=None)

    status = await service.proceed_producer_notes("nb1", "SCRUBBED_ARTIFACT_001", "Fix beat 2")

    assert status.task_id == "SCRUBBED_ARTIFACT_001"
    assert status.status == GenerationState.IN_PROGRESS
    [(method, params, kwargs)] = rpc.calls
    assert method is RPCMethod.PROCEED_PRODUCER_NOTES
    assert params[3] == [["Fix beat 2"]]
    assert kwargs["source_path"] == "/notebook/nb1"


@pytest.mark.asyncio
async def test_proceed_null_result_is_feature_unavailable() -> None:
    service = ArtifactGenerationService(
        rpc=_FakeRpc(None), notebooks=_NoNotebooks(), note_service=None
    )
    with pytest.raises(ArtifactFeatureUnavailableError) as excinfo:
        await service.proceed_producer_notes("nb1", "art", None)
    assert excinfo.value.method_id == "hRBcub"


def test_wrap_single_artifact_row_leaves_envelopes_and_non_rows_alone() -> None:
    assert wrap_single_artifact_row(["id", "t"]) == [["id", "t"]]
    assert wrap_single_artifact_row([["id", "t"]]) == [["id", "t"]]
    assert wrap_single_artifact_row(None) is None
    assert wrap_single_artifact_row([]) == []


# ---------------------------------------------------------------------------
# Row decoding
# ---------------------------------------------------------------------------


def test_notes_ready_row_decodes_summary_beats_and_card() -> None:
    artifact = decode_artifact(Artifact, _notes_ready_row())

    assert artifact.id == "SCRUBBED_ARTIFACT_001"
    assert artifact.is_pending_review
    assert artifact.status_str == "pending_review"
    notes = artifact.producer_notes
    assert isinstance(notes, ProducerNotes)
    assert notes.summary == "Scrubbed one-line summary of the visual treatment."
    assert len(notes.beats) == 7
    assert notes.beats[0] == "**Scrubbed beat 1**: Scrubbed beat description 1."
    assert notes.items == (notes.summary, *notes.beats)
    card = json.loads(notes.card_json or "")
    assert card["showFeedbackInput"] is True
    assert card["editable"] is False
    assert [item["label"] for item in card["items"]] == list(notes.beats)
    # The listing still decodes the rest of the video row (style prompt echo).
    assert artifact.generation_prompt == "Scrubbed focus prompt"


def test_card_json_accepts_the_single_wrapper_seen_in_the_capture_note() -> None:
    row = _notes_ready_row()
    row[31] = ['{"title":"x"}']
    notes = ArtifactRow(row).producer_notes
    assert notes is not None
    assert notes.card_json == '{"title":"x"}'


def test_proceeded_and_ordinary_rows_have_no_notes() -> None:
    assert decode_artifact(Artifact, _proceeded_row()).producer_notes is None
    short_row = ["SCRUBBED_ARTIFACT_002", "t", 1, None, 3]
    assert ArtifactRow(short_row).producer_notes is None


@pytest.mark.parametrize(
    "block",
    [[], "drift", [None], [[1, 2]], [[[None], [1], []]]],
)
def test_unrecognised_notes_shapes_degrade_to_none(block: Any) -> None:
    row = _notes_ready_row()
    row[30] = block
    row[31] = None
    assert ArtifactRow(row).producer_notes is None


def test_notes_with_only_a_summary_have_no_beats() -> None:
    row = _notes_ready_row()
    row[30] = [[["Only a summary"]]]
    row[31] = None
    notes = ArtifactRow(row).producer_notes
    assert notes == ProducerNotes(summary="Only a summary", beats=(), card_json=None)


# ---------------------------------------------------------------------------
# wait_for_completion on PENDING_REVIEW
# ---------------------------------------------------------------------------


class _Supervisor:
    def register_drain_hook(self, name: str, hook: object) -> None:
        return None


@pytest.mark.asyncio
async def test_poll_loop_returns_on_pending_review_instead_of_timing_out() -> None:
    statuses = [
        GenerationStatus(task_id="t", status=GenerationState.PENDING),
        GenerationStatus(task_id="t", status=GenerationState.IN_PROGRESS),
        GenerationStatus(task_id="t", status=GenerationState.PENDING_REVIEW),
    ]
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    async def poll_status(notebook_id: str, task_id: str) -> GenerationStatus:
        return statuses.pop(0)

    service = ArtifactPollingService(
        supervisor=_Supervisor(),  # type: ignore[arg-type]
        sleep=fake_sleep,
        monotonic=lambda: 0.0,
    )
    seen: list[str] = []
    result = await service._run_poll_loop(
        "nb",
        "t",
        initial_interval=1.0,
        max_interval=1.0,
        timeout=60.0,
        poll_status=poll_status,
        on_status_change=lambda status: seen.append(status.status),
    )

    assert result.is_pending_review
    assert not result.is_terminal
    assert seen == ["pending", "in_progress", "pending_review"]
    assert sleeps == [1.0, 1.0]


# ---------------------------------------------------------------------------
# Android refuses explicitly
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_android_rejects_review_notes_and_proceed() -> None:
    from notebooklm._android.artifacts import AndroidArtifactsAPI
    from notebooklm.exceptions import UnsupportedOperationError

    api = AndroidArtifactsAPI.__new__(AndroidArtifactsAPI)
    video = normalize_creation(
        raw.VideoCreationRequest(
            "nb", ("src",), "en", None, VideoFormat.EXPLAINER, None, None, review_notes=True
        ),
        WEB_CREATION_POLICY,
    )
    with pytest.raises(UnsupportedOperationError, match="review_notes"):
        await api._send_create_artifact(video)
    with pytest.raises(UnsupportedOperationError, match="proceed_producer_notes"):
        await api._send_proceed_producer_notes("nb", "art", None)

    capability = next(cap for cap in api.creation_capabilities if cap.family == "video")
    assert "review_notes" not in capability.supported_options
    assert any(item.startswith("review_notes:") for item in capability.limitations)

