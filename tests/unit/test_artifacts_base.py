"""Contract tests for backend-neutral artifact copy and export workflows."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from notebooklm._artifacts import ArtifactsAPI, _ArtifactCopyResult
from notebooklm._types.enums import ExportType, VideoFormat
from notebooklm.exceptions import ArtifactNotFoundError, DecodingError, RPCError, ValidationError
from notebooklm.types import (
    Artifact,
    ArtifactCustomizationChoices,
    CopiedArtifact,
    GenerationState,
    GenerationStatus,
    ProducerNotes,
)
from tests._fixtures.fake_core import declared_noop_operation_scope


class _ConcreteArtifacts(ArtifactsAPI):
    """Minimal backend proving each shared workflow needs one wire hook."""

    _operation_scope = staticmethod(declared_noop_operation_scope)

    def __init__(
        self,
        *,
        copy_result: _ArtifactCopyResult | Exception | None = None,
        export_result: Any = None,
        customization_result: ArtifactCustomizationChoices | None = None,
    ) -> None:
        self.copy_result = copy_result
        self.export_result = export_result
        self.customization_result = customization_result or ArtifactCustomizationChoices()
        self.copy_calls: list[tuple[str, list[str], str]] = []
        self.export_calls: list[tuple[str, str | None, str, ExportType, str | None]] = []
        self.customization_calls: list[str | None] = []
        self.proceed_calls: list[tuple[str, str, str | None]] = []

    async def _send_copy(
        self,
        notebook_id: str,
        artifact_ids: list[str],
        target_notebook_id: str,
    ) -> _ArtifactCopyResult:
        self.copy_calls.append((notebook_id, artifact_ids, target_notebook_id))
        if isinstance(self.copy_result, Exception):
            raise self.copy_result
        assert self.copy_result is not None
        return self.copy_result

    async def _send_export(
        self,
        notebook_id: str,
        artifact_id: str | None,
        title: str,
        export_type: ExportType,
        *,
        content: str | None,
    ) -> Any:
        self.export_calls.append((notebook_id, artifact_id, title, export_type, content))
        return self.export_result

    async def _read_customization_choices(
        self, notebook_id: str | None = None
    ) -> ArtifactCustomizationChoices:
        self.customization_calls.append(notebook_id)
        return self.customization_result

    async def _send_proceed_producer_notes(
        self, notebook_id: str, artifact_id: str, feedback: str | None
    ) -> GenerationStatus:
        self.proceed_calls.append((notebook_id, artifact_id, feedback))
        return GenerationStatus(task_id=artifact_id, status=GenerationState.IN_PROGRESS)

    async def _unsupported(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError

    _list_studio = _unsupported
    _send_create_artifact = _unsupported
    _download_with_legacy_prefetch = _unsupported
    prepare_downloads = _unsupported
    download = _unsupported
    delete = _unsupported
    download_audio = _unsupported
    download_data_table = _unsupported
    download_flashcards = _unsupported
    download_infographic = _unsupported
    download_mind_map = _unsupported
    download_quiz = _unsupported
    download_report = _unsupported
    download_slide_deck = _unsupported
    download_video = _unsupported
    generate_mind_map = _unsupported
    get_prompt = _unsupported
    list = _unsupported
    list_with_status = _unsupported
    rename = _unsupported
    retry_failed = _unsupported
    revise_slide = _unsupported
    suggest_reports = _unsupported


class _CreationArtifacts(_ConcreteArtifacts):
    def __init__(self) -> None:
        super().__init__()
        self.requests: list[Any] = []

    async def _resolve_source_ids(self, notebook_id, source_ids):
        return ["resolved"] if source_ids is None else source_ids

    async def _send_create_artifact(self, request):
        self.requests.append(request)
        return request


class _NormalizingCreationArtifacts(_CreationArtifacts):
    def __init__(self) -> None:
        super().__init__()
        self.normalized: list[Any] = []

    def _normalize_creation_request(self, request):
        self.normalized.append(request)
        return request


@pytest.mark.asyncio
async def test_customization_choices_delegates_to_the_single_typed_read_hook() -> None:
    expected = ArtifactCustomizationChoices()
    api = _ConcreteArtifacts(customization_result=expected)

    assert await api.get_customization_choices("nb") is expected
    assert api.customization_calls == ["nb"]


def test_creation_capabilities_are_immutable_implementation_metadata() -> None:
    """Advertise deferred support only for the implemented creation families."""
    capabilities = _ConcreteArtifacts().creation_capabilities
    assert isinstance(capabilities, tuple)
    assert next(item for item in capabilities if item.family == "video").supported_options == (
        "language",
        "instructions",
        "video_format",
        "video_style",
        "style_prompt",
        "later",
        "review_notes",
    )
    deferred_families = {
        "audio",
        "video",
        "report",
        "quiz",
        "flashcards",
        "infographic",
        "slide_deck",
    }
    for capability in capabilities:
        assert ("later" in capability.supported_options) == (capability.family in deferred_families)


@pytest.mark.asyncio
async def test_public_generation_constructs_a_closed_request_and_preserves_empty_sources() -> None:
    api = _CreationArtifacts()
    omitted = await api.generate_quiz("nb", None, instructions="focus")
    explicit_empty = await api.generate_quiz("nb", [], instructions="focus")

    assert omitted.source_ids == ("resolved",)
    assert explicit_empty.source_ids == ()
    assert type(omitted) is type(explicit_empty)


@pytest.mark.asyncio
async def test_public_generation_normalizes_the_typed_request_before_sending() -> None:
    api = _NormalizingCreationArtifacts()

    await api.generate_audio("nb", ["source"], instructions="focus")

    assert api.normalized == api.requests


@pytest.mark.asyncio
async def test_export_wrappers_route_through_the_single_typed_hook() -> None:
    marker = object()
    api = _ConcreteArtifacts(export_result=marker)

    assert await api.export_report("nb", "report", "Report", ExportType.DOCS) is marker
    assert await api.export_data_table("nb", "table", "Table") is marker
    assert (
        await api.export(
            "nb",
            title="Literal",
            export_type=ExportType.SHEETS,
            content="a,b\n1,2",
        )
        is marker
    )
    assert api.export_calls == [
        ("nb", "report", "Report", ExportType.DOCS, None),
        ("nb", "table", "Table", ExportType.SHEETS, None),
        ("nb", None, "Literal", ExportType.SHEETS, "a,b\n1,2"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("artifact_id", "content"),
    [(None, None), ("artifact", "literal")],
)
async def test_export_rejects_invalid_target_before_the_hook(
    artifact_id: str | None,
    content: str | None,
) -> None:
    api = _ConcreteArtifacts(export_result=object())

    with pytest.raises(ValidationError, match="exactly one"):
        await api.export("nb", artifact_id, content=content)

    assert api.export_calls == []


@pytest.mark.asyncio
async def test_copy_returns_committed_rows_and_warns_once_for_a_partial_result(
    caplog: pytest.LogCaptureFixture,
) -> None:
    copied = CopiedArtifact(
        original_id="artifact-a",
        artifact=Artifact(id="copied-a", title="Copy", _artifact_type=4, status=3),
    )
    api = _ConcreteArtifacts(copy_result=_ArtifactCopyResult([copied], "fake.CopyArtifactsAsync"))

    with caplog.at_level(logging.WARNING, logger="notebooklm._artifacts"):
        result = await api.copy("nb", ["artifact-b", "artifact-a"], "target")

    assert result == [copied]
    assert api.copy_calls == [("nb", ["artifact-b", "artifact-a"], "target")]
    assert caplog.messages == [
        "CopyArtifactsAsync copied 1 of 2 artifact(s) into target; not copied: artifact-b"
    ]


@pytest.mark.asyncio
async def test_copy_distinguishes_empty_and_malformed_mapping_failures() -> None:
    empty = _ConcreteArtifacts(copy_result=_ArtifactCopyResult([], "fake.CopyArtifactsAsync"))
    with pytest.raises(ArtifactNotFoundError) as missing:
        await empty.copy("nb", ["artifact-a"], "target")
    assert missing.value.method_id == "fake.CopyArtifactsAsync"

    malformed = _ConcreteArtifacts(
        copy_result=_ArtifactCopyResult(
            [],
            "fake.CopyArtifactsAsync",
            malformed_count=2,
            raw_response="[['broken']]",
        )
    )
    with pytest.raises(DecodingError) as decoding:
        await malformed.copy("nb", ["artifact-a"], "target")
    assert decoding.value.method_id == "fake.CopyArtifactsAsync"
    assert decoding.value.raw_response == "[['broken']]"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("artifact_ids", "target", "message"),
    [
        ([], "target", "must not be empty"),
        (["artifact-a", ""], "target", "must not contain empty entries"),
        (["artifact-a"], "", "target_notebook_id must not be empty"),
    ],
)
async def test_copy_rejects_invalid_inputs_before_the_hook(
    artifact_ids: list[str],
    target: str,
    message: str,
) -> None:
    api = _ConcreteArtifacts(copy_result=_ArtifactCopyResult([], "fake.CopyArtifactsAsync"))

    with pytest.raises(ValidationError, match=message):
        await api.copy("nb", artifact_ids, target)

    assert api.copy_calls == []


@pytest.mark.asyncio
async def test_copy_propagates_the_backend_exception_by_identity() -> None:
    error = RPCError("backend-specific failure", method_id="fake.CopyArtifactsAsync")
    api = _ConcreteArtifacts(copy_result=error)

    with pytest.raises(RPCError) as raised:
        await api.copy("nb", ["artifact-a"], "target")

    assert raised.value is error


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("feedback", "sent"),
    [(None, None), ("", None), ("   ", None), ("  Open with the number  ", "Open with the number")],
)
async def test_proceed_producer_notes_normalizes_feedback_before_the_hook(feedback, sent) -> None:
    api = _ConcreteArtifacts()
    status = await api.proceed_producer_notes("nb", "art", feedback)
    assert api.proceed_calls == [("nb", "art", sent)]
    assert status.task_id == "art"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("artifact_id", "feedback", "message"),
    [
        ("", None, "artifact_id must be a non-empty string"),
        ("  ", None, "artifact_id must be a non-empty string"),
        ("art", 42, "feedback must be a string or None"),
    ],
)
async def test_proceed_producer_notes_rejects_invalid_inputs_before_the_hook(
    artifact_id, feedback, message
) -> None:
    api = _ConcreteArtifacts()
    with pytest.raises(ValidationError, match=message):
        await api.proceed_producer_notes("nb", artifact_id, feedback)
    assert api.proceed_calls == []


@pytest.mark.asyncio
async def test_get_producer_notes_reads_the_decoded_artifact() -> None:
    notes = ProducerNotes(summary="Dashboard", beats=("**One**: a",), card_json=None)
    api = _ConcreteArtifacts()

    async def fake_get(notebook_id: str, artifact_id: str) -> Artifact:
        return Artifact(
            id=artifact_id, title="t", _artifact_type=3, status=6, producer_notes=notes
        )

    api.get = fake_get  # type: ignore[method-assign]
    assert await api.get_producer_notes("nb", "art") is notes


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"review_notes": "yes"}, "review_notes must be a bool"),
        (
            {"review_notes": True, "video_format": VideoFormat.CINEMATIC},
            "Producer-notes review is not supported for cinematic video",
        ),
    ],
)
async def test_generate_video_validates_review_notes_before_io(kwargs, message) -> None:
    api = _CreationArtifacts()
    with pytest.raises(ValidationError, match=message):
        await api.generate_video("nb", None, **kwargs)
    assert api.requests == []


@pytest.mark.asyncio
async def test_generate_video_carries_review_notes_into_the_creation_request() -> None:
    api = _CreationArtifacts()
    await api.generate_video("nb", ["src"], review_notes=True, later=True)
    (request,) = api.requests
    assert request.review_notes is True
    assert request.later is True
