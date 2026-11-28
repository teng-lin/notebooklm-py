"""Private artifact generation service implementation.

Holds the ``generate_*`` / ``revise_slide`` / ``retry_failed`` kickoff paths
extracted from :class:`~notebooklm._artifacts.ArtifactsAPI` (the facade keeps
thin delegators preserving the public signatures). This service owns only the
RPC dispatch surface, the source-id resolver, and the note-row primitives — no
polling/status state lives here.
"""

from __future__ import annotations

import builtins
import hashlib
import json as json_module
import logging
from typing import TYPE_CHECKING, Any

from ..._env import get_default_language
from ..._idempotency import (
    attach_journal_entry,
    bind_operation_journal_entries,
    call_unconfirmed_on_transport_loss,
    claim_generation_entry,
)
from ..._request_policy import RequestPolicyOwner, request_scoped
from ..._types.artifacts import _status_from_code
from ..._types.enums import (
    AudioFormat,
    AudioLength,
    InfographicDetail,
    InfographicOrientation,
    InfographicStyle,
    QuizDifficulty,
    QuizQuantity,
    QuizQuestionType,
    ReportFormat,
    SlideDeckFormat,
    SlideDeckLength,
    VideoFormat,
    VideoStyle,
)
from ..._types.research import MindMapResult
from ...exceptions import (
    ArtifactFeatureUnavailableError,
    DecodingError,
    NotebookLMError,
    ValidationError,
)
from ...outcomes import CommitState
from ...rpc import (
    RPCMethod,
    safe_index,
)
from ...types import GenerationStatus
from ..params.artifacts import (
    build_audio_artifact_params,
    build_cinematic_video_artifact_params,
    build_data_table_artifact_params,
    build_flashcards_artifact_params,
    build_infographic_artifact_params,
    build_mind_map_params,
    build_proceed_producer_notes_params,
    build_quiz_artifact_params,
    build_report_artifact_params,
    build_retry_artifact_params,
    build_revise_slide_params,
    build_slide_deck_artifact_params,
    build_video_artifact_params,
)

if TYPE_CHECKING:
    from ..._notebook_metadata import NotebookSourceIdProvider
    from ..contracts import RpcCaller
    from ..notes import NoteService

from ..rows import artifacts as _artifact_rows

logger = logging.getLogger("notebooklm._artifact.generation")


class ArtifactGenerationService(RequestPolicyOwner):
    """Generation kickoff operations extracted from :class:`ArtifactsAPI`.

    Peer to :class:`~notebooklm._web.artifact.downloads.ArtifactDownloadService`
    and :class:`~notebooklm._artifact.polling.ArtifactPollingService`. Injected
    with the RPC caller, the source-id resolver, and the note-row service so the
    generate paths carry no other facade state.
    """

    def __init__(
        self,
        *,
        rpc: RpcCaller,
        notebooks: NotebookSourceIdProvider,
        note_service: NoteService,
    ) -> None:
        self._rpc = rpc
        self._notebooks = notebooks
        self._note_service = note_service

    @request_scoped
    async def generate_audio(
        self,
        notebook_id: str,
        source_ids: builtins.list[str] | None = None,
        language: str | None = "en",
        instructions: str | None = None,
        audio_format: AudioFormat | None = None,
        audio_length: AudioLength | None = None,
    ) -> GenerationStatus:
        """Generate an Audio Overview (podcast)."""
        if language is None:
            language = get_default_language()
        if source_ids is None:
            source_ids = await self._notebooks.get_source_ids(notebook_id)

        params = build_audio_artifact_params(
            notebook_id,
            source_ids,
            language=language,
            instructions=instructions,
            audio_format=audio_format,
            audio_length=audio_length,
        )
        return await self._call_generate(
            notebook_id,
            params,
            null_result_artifact_type="audio",
        )

    @request_scoped
    async def generate_video(
        self,
        notebook_id: str,
        source_ids: builtins.list[str] | None = None,
        language: str | None = "en",
        instructions: str | None = None,
        video_format: VideoFormat | None = None,
        video_style: VideoStyle | None = None,
        style_prompt: str | None = None,
    ) -> GenerationStatus:
        """Generate a Video Overview."""
        if language is None:
            language = get_default_language()

        if source_ids is None:
            source_ids = await self._notebooks.get_source_ids(notebook_id)

        params = build_video_artifact_params(
            notebook_id,
            source_ids,
            language=language,
            instructions=instructions,
            video_format=video_format,
            video_style=video_style,
            style_prompt=style_prompt,
        )
        return await self._call_generate(
            notebook_id,
            params,
            null_result_artifact_type="video",
        )

    @request_scoped
    async def generate_cinematic_video(
        self,
        notebook_id: str,
        source_ids: builtins.list[str] | None = None,
        language: str | None = "en",
        instructions: str | None = None,
    ) -> GenerationStatus:
        """Generate a Cinematic Video Overview."""
        if language is None:
            language = get_default_language()
        if source_ids is None:
            source_ids = await self._notebooks.get_source_ids(notebook_id)

        params = build_cinematic_video_artifact_params(
            notebook_id,
            source_ids,
            language=language,
            instructions=instructions,
        )
        return await self._call_generate(
            notebook_id,
            params,
            null_result_artifact_type="cinematic video",
        )

    @request_scoped
    async def generate_report(
        self,
        notebook_id: str,
        report_format: ReportFormat = ReportFormat.BRIEFING_DOC,
        source_ids: builtins.list[str] | None = None,
        language: str | None = "en",
        custom_prompt: str | None = None,
        extra_instructions: str | None = None,
    ) -> GenerationStatus:
        """Generate a report artifact."""
        if language is None:
            language = get_default_language()
        if source_ids is None:
            source_ids = await self._notebooks.get_source_ids(notebook_id)

        params = build_report_artifact_params(
            notebook_id,
            source_ids,
            report_format=report_format,
            language=language,
            custom_prompt=custom_prompt,
            extra_instructions=extra_instructions,
        )
        return await self._call_generate(
            notebook_id,
            params,
            null_result_artifact_type="report",
        )

    @request_scoped
    async def generate_study_guide(
        self,
        notebook_id: str,
        source_ids: builtins.list[str] | None = None,
        language: str | None = "en",
        extra_instructions: str | None = None,
    ) -> GenerationStatus:
        """Generate a study guide report."""
        if language is None:
            language = get_default_language()
        return await self.generate_report(
            notebook_id,
            report_format=ReportFormat.STUDY_GUIDE,
            source_ids=source_ids,
            language=language,
            extra_instructions=extra_instructions,
        )

    @request_scoped
    async def generate_quiz(
        self,
        notebook_id: str,
        source_ids: builtins.list[str] | None = None,
        instructions: str | None = None,
        quantity: QuizQuantity | None = None,
        difficulty: QuizDifficulty | None = None,
        language: str | None = None,
        question_types: builtins.list[QuizQuestionType] | None = None,
        include_images: bool | None = None,
    ) -> GenerationStatus:
        """Generate a quiz."""
        if source_ids is None:
            source_ids = await self._notebooks.get_source_ids(notebook_id)

        params = build_quiz_artifact_params(
            notebook_id,
            source_ids,
            instructions=instructions,
            quantity=quantity,
            difficulty=difficulty,
            language=language,
            question_types=question_types,
            include_images=include_images,
        )
        return await self._call_generate(
            notebook_id,
            params,
            null_result_artifact_type="quiz",
        )

    @request_scoped
    async def generate_flashcards(
        self,
        notebook_id: str,
        source_ids: builtins.list[str] | None = None,
        instructions: str | None = None,
        quantity: QuizQuantity | None = None,
        difficulty: QuizDifficulty | None = None,
        language: str | None = None,
        include_images: bool | None = None,
    ) -> GenerationStatus:
        """Generate flashcards."""
        if source_ids is None:
            source_ids = await self._notebooks.get_source_ids(notebook_id)

        params = build_flashcards_artifact_params(
            notebook_id,
            source_ids,
            instructions=instructions,
            quantity=quantity,
            difficulty=difficulty,
            language=language,
            include_images=include_images,
        )
        return await self._call_generate(
            notebook_id,
            params,
            null_result_artifact_type="flashcards",
        )

    @request_scoped
    async def generate_infographic(
        self,
        notebook_id: str,
        source_ids: builtins.list[str] | None = None,
        language: str | None = "en",
        instructions: str | None = None,
        orientation: InfographicOrientation | None = None,
        detail_level: InfographicDetail | None = None,
        style: InfographicStyle | None = None,
    ) -> GenerationStatus:
        """Generate an infographic."""
        if language is None:
            language = get_default_language()
        if source_ids is None:
            source_ids = await self._notebooks.get_source_ids(notebook_id)

        params = build_infographic_artifact_params(
            notebook_id,
            source_ids,
            language=language,
            instructions=instructions,
            orientation=orientation,
            detail_level=detail_level,
            style=style,
        )
        return await self._call_generate(
            notebook_id,
            params,
            null_result_artifact_type="infographic",
        )

    @request_scoped
    async def generate_slide_deck(
        self,
        notebook_id: str,
        source_ids: builtins.list[str] | None = None,
        language: str | None = "en",
        instructions: str | None = None,
        slide_format: SlideDeckFormat | None = None,
        slide_length: SlideDeckLength | None = None,
    ) -> GenerationStatus:
        """Generate a slide deck."""
        if language is None:
            language = get_default_language()
        if source_ids is None:
            source_ids = await self._notebooks.get_source_ids(notebook_id)

        params = build_slide_deck_artifact_params(
            notebook_id,
            source_ids,
            language=language,
            instructions=instructions,
            slide_format=slide_format,
            slide_length=slide_length,
        )
        return await self._call_generate(
            notebook_id,
            params,
            null_result_artifact_type="slide deck",
        )

    async def revise_slide(
        self,
        notebook_id: str,
        artifact_id: str,
        slide_index: int,
        prompt: str,
    ) -> GenerationStatus:
        """Revise an individual slide in a completed slide deck using a prompt."""
        if slide_index < 0:
            raise ValidationError(f"slide_index must be >= 0, got {slide_index}")

        params = build_revise_slide_params(artifact_id, slide_index, prompt)
        # v0.8.0 (#1342): a synchronous refusal (``RPCError``) propagates rather
        # than being swallowed into a soft ``status="failed"`` return.
        result = await call_unconfirmed_on_transport_loss(
            lambda: self._rpc.rpc_call(
                RPCMethod.REVISE_SLIDE,
                params,
                source_path=f"/notebook/{notebook_id}",
                allow_null=True,
                # See ``_call_generate``: a server-stated rejection reason beats the
                # client's "feature unavailable" guess (#2188).
                raise_on_null_status=True,
            ),
            method=RPCMethod.REVISE_SLIDE,
            what="the slide revision",
        )
        if result is None:
            logger.warning("REVISE_SLIDE returned null result for artifact %s", artifact_id)
            raise ArtifactFeatureUnavailableError(
                "slide revision",
                method_id=RPCMethod.REVISE_SLIDE.value,
            )
        return self._parse_generation_result(result, method_id=RPCMethod.REVISE_SLIDE.value)

    async def retry_failed(self, notebook_id: str, artifact_id: str) -> GenerationStatus:
        """Retry a failed Studio artifact in place (the UI "Retry" action).

        Re-runs generation for an already-failed artifact *without* deleting it
        first. The same ``artifact_id`` is preserved and returned as the task
        id, so existing ``poll_status`` / ``wait_for_completion`` flows keep
        working — an accepted retry comes back as
        ``GenerationStatus(status="pending")``: the response row carries wire
        code 1 (``ARTIFACT_STATUS_INITIALIZED``), i.e. re-queued but not yet
        picked up, advancing to ``"in_progress"`` on a later poll. Before #2127
        that code was mislabelled ``"in_progress"``.

        Follows the ADR-0019 "async kickoff" contract: a synchronous server
        refusal (``USER_DISPLAYABLE_ERROR`` — rate limit, quota, or a
        non-retryable artifact) **raises** ``RateLimitError`` / ``RPCError``
        rather than returning ``status="failed"``, matching the v0.8.0 behavior
        of the sibling ``generate_*`` / ``revise_slide`` methods (#1342).

        ``notebook_id`` is routing-only — it sets the ``source_path`` header;
        the artifact is identified solely by ``artifact_id`` (same trait as
        ``revise_slide``).
        """
        params = build_retry_artifact_params(artifact_id)
        # A USER_DISPLAYABLE_ERROR refusal propagates as RateLimitError/RPCError
        # per ADR-0019 "async kickoff", matching _call_generate / revise_slide
        # after v0.8.0 (#1342).
        #
        # ``allow_null=True`` lets a null decode through to the explicit
        # ``result is None`` guard below (the golden fixture pins the
        # normal-success row, so it records ``allow_null: false`` for that
        # happy-path decode — the two are not in conflict).
        result = await call_unconfirmed_on_transport_loss(
            lambda: self._rpc.rpc_call(
                RPCMethod.RETRY_ARTIFACT,
                params,
                source_path=f"/notebook/{notebook_id}",
                allow_null=True,
                # See ``_call_generate``: a server-stated rejection reason beats the
                # client's "feature unavailable" guess (#2188).
                raise_on_null_status=True,
            ),
            method=RPCMethod.RETRY_ARTIFACT,
            what="the failed-artifact retry",
        )
        if result is None:
            logger.warning("RETRY_ARTIFACT returned null result for artifact %s", artifact_id)
            raise ArtifactFeatureUnavailableError(
                "retry",
                method_id=RPCMethod.RETRY_ARTIFACT.value,
            )
        # This matches revise_slide / generate_* after v0.8.0 (#1342):
        # no-task rows raise instead of being reported as started-then-failed.
        # A structurally-short row still raises ``UnknownRPCMethodError`` from
        # ``safe_index`` inside ``_parse_generation_result``.
        status = self._parse_generation_result(result, method_id=RPCMethod.RETRY_ARTIFACT.value)
        if not status.task_id:
            logger.warning("RETRY_ARTIFACT returned a row with no artifact id: %r", result)
            raise ArtifactFeatureUnavailableError(
                "retry",
                method_id=RPCMethod.RETRY_ARTIFACT.value,
            )
        return status

    async def proceed_producer_notes(
        self,
        notebook_id: str,
        artifact_id: str,
        feedback: str | None,
    ) -> GenerationStatus:
        """Resume a Video Overview paused for producer-notes review.

        Same async-kickoff contract as :meth:`retry_failed`: a refusal raises,
        a null result raises :class:`ArtifactFeatureUnavailableError`, and an
        accepted proceed returns the same ``artifact_id`` (observed back in
        ``ARTIFACT_STATUS_PROCESSING`` -> ``"in_progress"``). The response was
        captured as the artifact row; both the bare row and the
        ``[row]`` envelope ``RETRY_ARTIFACT`` uses are accepted.
        """
        params = build_proceed_producer_notes_params(artifact_id, feedback)
        method = RPCMethod.PROCEED_PRODUCER_NOTES
        result = await call_unconfirmed_on_transport_loss(
            lambda: self._rpc.rpc_call(
                method,
                params,
                source_path=f"/notebook/{notebook_id}",
                allow_null=True,
                raise_on_null_status=True,
            ),
            method=method,
            what="the producer-notes proceed",
        )
        result = _artifact_rows.wrap_single_artifact_row(result)
        if result is None:
            logger.warning("PROCEED_PRODUCER_NOTES returned null result for artifact %s", artifact_id)
            raise ArtifactFeatureUnavailableError("producer notes", method_id=method.value)
        # A row with no id raises inside _parse_generation_result (#1342).
        return self._parse_generation_result(result, method_id=method.value)

    @request_scoped
    async def generate_data_table(
        self,
        notebook_id: str,
        source_ids: builtins.list[str] | None = None,
        language: str | None = "en",
        instructions: str | None = None,
    ) -> GenerationStatus:
        """Generate a data table."""
        if language is None:
            language = get_default_language()
        if source_ids is None:
            source_ids = await self._notebooks.get_source_ids(notebook_id)

        params = build_data_table_artifact_params(
            notebook_id,
            source_ids,
            language=language,
            instructions=instructions,
        )
        return await self._call_generate(
            notebook_id,
            params,
            null_result_artifact_type="data table",
        )

    @request_scoped
    async def generate_mind_map(
        self,
        notebook_id: str,
        source_ids: builtins.list[str] | None = None,
        language: str | None = "en",
        instructions: str | None = None,
    ) -> MindMapResult:
        """Generate a note-backed mind map and persist it as a note.

        Returns:
            A :class:`~notebooklm._types.research.MindMapResult` with
            ``mind_map`` (the parsed mind-map structure, or ``None`` on an
            empty response) and ``note_id`` (the persisted note id, or
            ``None``). Use attribute access (``result.mind_map``).
        """
        if language is None:
            language = get_default_language()
        if source_ids is None:
            source_ids = await self._notebooks.get_source_ids(notebook_id)

        params = build_mind_map_params(
            source_ids,
            language=language,
            instructions=instructions,
        )

        # GENERATE_MIND_MAP is the live ``ActOnSources`` — a generic
        # source-action op we drive with mind-map params; it is classified
        # NON_IDEMPOTENT_NO_RETRY in ``_web.policy``. ``operation_variant=None``
        # is passed explicitly to document this call site as the no-variant
        # default (the registry resolves the same entry either way; the explicit
        # kwarg is a future-proofing marker for a possible variant table).
        result = await call_unconfirmed_on_transport_loss(
            lambda: self._rpc.rpc_call(
                RPCMethod.GENERATE_MIND_MAP,
                params,
                source_path=f"/notebook/{notebook_id}",
                allow_null=True,
                # #2290: a status-tagged null is a server rejection, not an empty success.
                raise_on_null_status=True,
                operation_variant=None,
            ),
            method=RPCMethod.GENERATE_MIND_MAP,
            what="ActOnSources mind-map generation",
        )

        # The two-level ``[[mind_map_json]]`` leaf descent is centralised behind
        # ``unwrap_mind_map_generation_leaf`` (#1491); the sentinel marks absence
        # (a present leaf, incl. ``None``, is processed as before).
        mind_map_json = _artifact_rows.unwrap_mind_map_generation_leaf(
            result, method_id=RPCMethod.GENERATE_MIND_MAP.value, source="ArtifactsAPI"
        )
        if mind_map_json is not _artifact_rows.MIND_MAP_LEAF_ABSENT:
            if isinstance(mind_map_json, str):
                try:
                    mind_map_data = json_module.loads(mind_map_json)
                except json_module.JSONDecodeError:
                    mind_map_data = mind_map_json
                    mind_map_json = str(mind_map_json)
            else:
                mind_map_data = mind_map_json
                mind_map_json = json_module.dumps(mind_map_json)

            # Only accept ``name`` when it is a non-empty ``str`` — a
            # malformed tree with a ``null``/numeric ``name`` would otherwise
            # flow into the note title and frozen ``MindMap.title: str``
            # (issue #1270).
            title = "Mind Map"
            if isinstance(mind_map_data, dict):
                name = mind_map_data.get("name")
                if isinstance(name, str) and name:
                    title = name

            # ``NoteService.create_note`` raises ``RPCError`` when the
            # server omits a usable row id (issue #1162); on success it
            # always returns a ``Note`` with a non-empty id. The
            # ``note.id or None`` below is therefore defensive only —
            # it preserves the public dict contract ("note_id is None
            # means persistence failed") for any future degenerate
            # shape, but the empty-id case now surfaces as an error
            # rather than a silent ``{"note_id": None}``.
            note = await self._note_service.create_note(
                notebook_id, title=title, content=mind_map_json
            )
            return MindMapResult(
                mind_map=mind_map_data,
                note_id=note.id or None,
                created_at=note.created_at,
            )

        return MindMapResult(mind_map=None, note_id=None)

    async def _call_generate(
        self,
        notebook_id: str,
        params: builtins.list[Any],
        *,
        null_result_artifact_type: str | None = None,
    ) -> GenerationStatus:
        """Make a generation RPC call with error handling."""
        # Best-effort debug label over the OUTGOING request body; the ``[2:3]``
        # slice-pick keeps it off ``name[int]`` (== old guarded ``params[2]``).
        # Unpack the at-most-one-element slice rather than ``next(iter(...))`` so
        # the single-element invariant is explicit (no StopIteration path).
        descriptor = None
        if params[2:3]:
            (descriptor,) = params[2:3]
        artifact_type = "unknown"
        if isinstance(descriptor, list) and descriptor[2:3]:
            (artifact_type,) = descriptor[2:3]
        logger.debug("Generating artifact type=%s in notebook %s", artifact_type, notebook_id)
        fingerprint = hashlib.sha256(
            repr((id(self._rpc), notebook_id, params)).encode("utf-8", errors="replace")
        ).hexdigest()
        journal_entry = claim_generation_entry(
            method=RPCMethod.CREATE_ARTIFACT.value,
            semantic_key=fingerprint,
        )
        # CREATE_ARTIFACT is NON_IDEMPOTENT_NO_RETRY (``_web.policy``).
        # ``operation_variant=None`` marks this call site as the no-variant
        # default (a future-proofing marker; the registry resolves the same).
        # v0.8.0 (#1342): a synchronous refusal (couldn't-start, ``RPCError``)
        # propagates rather than being swallowed into a soft
        # ``status="failed"`` return.
        with bind_operation_journal_entries(journal_entry):
            result = await call_unconfirmed_on_transport_loss(
                lambda: self._rpc.rpc_call(
                    RPCMethod.CREATE_ARTIFACT,
                    params,
                    source_path=f"/notebook/{notebook_id}",
                    allow_null=True,
                    operation_variant=None,
                    # ``allow_null=True`` keeps the "no task row" case decodable so the
                    # ``ArtifactFeatureUnavailableError`` below can name the artifact
                    # type. ``raise_on_null_status=True`` stops that guess from
                    # overwriting a reason the server DID give: live-verified
                    # 2026-08-13, a source-less notebook answers
                    # ``[["wrb.fr","R7cb6c",null,null,null,[3],"generic"]]`` — an
                    # explicit INVALID_ARGUMENT that used to be reported as
                    # "Audio generation is unavailable" (#2188).
                    raise_on_null_status=True,
                ),
                method=RPCMethod.CREATE_ARTIFACT,
                what="CreateArtifact",
                journal_entry=journal_entry,
            )
        if result is None and null_result_artifact_type is not None:
            journal_entry.record(CommitState.REJECTED, "decoded null refusal")
            error = ArtifactFeatureUnavailableError(
                null_result_artifact_type,
                method_id=RPCMethod.CREATE_ARTIFACT.value,
            )
            raise attach_journal_entry(error, journal_entry)
        try:
            status = self._parse_generation_result(
                result, method_id=RPCMethod.CREATE_ARTIFACT.value
            )
        except NotebookLMError as exc:
            attach_journal_entry(exc, journal_entry)
            raise
        journal_entry.record(
            CommitState.CONFIRMED,
            "decoded artifact generation",
            known_resource_ids=((status.task_id,) if status.task_id else ()),
        )
        return status

    def _parse_generation_result(
        self,
        result: Any,
        *,
        method_id: str,
        source: str = "_parse_generation_result",
    ) -> GenerationStatus:
        """Parse generation API result into GenerationStatus."""
        artifact_id = safe_index(result, 0, 0, method_id=method_id, source=source)

        if artifact_id:
            status_code = safe_index(result, 0, 4, method_id=method_id, source=source)
            return GenerationStatus(task_id=artifact_id, status=_status_from_code(status_code))

        # v0.8.0 (#1342): a missing id means no task was created — raise.
        # Null id (feature gated) -> ArtifactFeatureUnavailableError; else drift.
        if artifact_id is None:
            raise ArtifactFeatureUnavailableError("artifact", method_id=method_id)
        raise DecodingError(f"No artifact id (source={source})", method_id=method_id)
