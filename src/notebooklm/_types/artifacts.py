"""Private artifact type implementations."""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Final

from .._deprecation import warn_registered_deprecation
from .artifact_content import (
    ArtifactInfographic,
    ArtifactMedia,
    ArtifactSlide,
    ArtifactUserState,
)
from .common import UnknownTypeWarning
from .enums import (
    FLASHCARDS_VARIANT,
    INTERACTIVE_MIND_MAP_VARIANT,
    QUIZ_VARIANT,
    ArtifactStatus,
    ArtifactTypeCode,
    ReportFormat,
    artifact_status_to_str,
)


class ArtifactType(str, Enum):
    """User-facing artifact types.

    This is a str enum that hides internal variant complexity. For example,
    quizzes, flashcards, and interactive mind maps are all type 4 internally,
    distinguished by variant.

    Comparisons work with both enum members and strings:
        artifact.kind == ArtifactType.AUDIO  # True
        artifact.kind == "audio"             # Also True
    """

    AUDIO = "audio"
    VIDEO = "video"
    REPORT = "report"
    QUIZ = "quiz"
    FLASHCARDS = "flashcards"
    MIND_MAP = "mind_map"
    INFOGRAPHIC = "infographic"
    SLIDE_DECK = "slide_deck"
    DATA_TABLE = "data_table"
    FANTASY_MAP = "fantasy_map"
    FILE = "file"
    UNKNOWN = "unknown"


class ArtifactListingComponent(str, Enum):
    """A backing read that contributes to the aggregate artifact namespace."""

    STUDIO_ARTIFACTS = "studio_artifacts"
    NOTE_BACKED_MIND_MAPS = "note_backed_mind_maps"


_warned_artifact_types: set[tuple[int, int | None]] = set()


_ARTIFACT_TYPE_CODE_MAP: dict[int, ArtifactType] = {
    1: ArtifactType.AUDIO,
    2: ArtifactType.REPORT,
    3: ArtifactType.VIDEO,
    5: ArtifactType.MIND_MAP,
    6: ArtifactType.FANTASY_MAP,
    7: ArtifactType.INFOGRAPHIC,
    8: ArtifactType.SLIDE_DECK,
    9: ArtifactType.DATA_TABLE,
    10: ArtifactType.FILE,
}


_REPORT_KIND_MAP: dict[str, ReportFormat] = {
    "Briefing Doc": ReportFormat.BRIEFING_DOC,
    "Study Guide": ReportFormat.STUDY_GUIDE,
    "Blog Post": ReportFormat.BLOG_POST,
    "Concept Explanation": ReportFormat.CONCEPT_EXPLANATION,
    "Custom Report": ReportFormat.CUSTOM,
}


def _map_artifact_kind(artifact_type: int, variant: int | None) -> ArtifactType:
    """Convert internal artifact type and variant to user-facing ArtifactType.

    Args:
        artifact_type: Raw ArtifactTypeCode integer from LIST_ARTIFACTS, or the
            genuine backend mind-map code also used for adapted note-backed
            mind maps.
        variant: Optional variant code (e.g., for quiz vs flashcards vs
            interactive mind map).

    Returns:
        ArtifactType enum member. Returns UNKNOWN for unrecognized types.
    """
    # Resolve the type-4 family (QUIZ / FLASHCARDS / interactive mind map) by variant.
    if artifact_type == ArtifactTypeCode.QUIZ.value:
        if variant == FLASHCARDS_VARIANT:
            return ArtifactType.FLASHCARDS
        elif variant == QUIZ_VARIANT:
            return ArtifactType.QUIZ
        elif variant == INTERACTIVE_MIND_MAP_VARIANT:
            # Interactive mind map: a studio artifact in the type-4 family,
            # distinct from the note-backed mind map (adapted as type 5).
            return ArtifactType.MIND_MAP
        else:
            key = (artifact_type, variant)
            if key not in _warned_artifact_types:
                _warned_artifact_types.add(key)
                warnings.warn(
                    f"Unknown type-4 (quiz / flashcards / mind-map) variant {variant}. "
                    "Consider updating notebooklm-py to the latest version.",
                    UnknownTypeWarning,
                    stacklevel=3,
                )
            return ArtifactType.UNKNOWN

    result = _ARTIFACT_TYPE_CODE_MAP.get(artifact_type)
    if result is None:
        key = (artifact_type, variant)
        if key not in _warned_artifact_types:
            _warned_artifact_types.add(key)
            warnings.warn(
                f"Unknown artifact type {artifact_type}. "
                "Consider updating notebooklm-py to the latest version.",
                UnknownTypeWarning,
                stacklevel=3,
            )
        return ArtifactType.UNKNOWN
    return result


def _is_valid_artifact_url(value: Any) -> bool:
    """Return True when ``value`` looks like a downloadable artifact URL."""
    return isinstance(value, str) and value.startswith(("http://", "https://"))


def _extract_audio_artifact_url(data: list[Any]) -> str | None:
    from .._web.rows.artifacts import ArtifactRow

    return ArtifactRow(data).artifact_url(ArtifactTypeCode.AUDIO.value, suppress_drift=True)


def _extract_video_artifact_url(data: list[Any]) -> str | None:
    from .._web.rows.artifacts import ArtifactRow

    return ArtifactRow(data).artifact_url(ArtifactTypeCode.VIDEO.value, suppress_drift=True)


def _extract_infographic_artifact_url(data: list[Any]) -> str | None:
    from .._web.rows.artifacts import ArtifactRow

    return ArtifactRow(data).artifact_url(ArtifactTypeCode.INFOGRAPHIC.value, suppress_drift=True)


def _extract_slide_deck_artifact_url(data: list[Any]) -> str | None:
    """Extract the slide-deck PDF URL. The PPTX URL at ``data[16][4]`` is not
    surfaced — callers wanting PPTX should use ``download_slide_deck(output_format="pptx")``."""
    from .._web.rows.artifacts import ArtifactRow

    return ArtifactRow(data).artifact_url(ArtifactTypeCode.SLIDE_DECK.value, suppress_drift=True)


def _extract_artifact_url(data: list[Any], artifact_type: int | None) -> str | None:
    """Extract a public download URL from known artifact response shapes."""
    if artifact_type is None:
        return None
    from .._web.rows.artifacts import ArtifactRow

    return ArtifactRow(data).artifact_url(artifact_type, suppress_drift=True)


@dataclass(frozen=True)
class ProducerNotes:
    """Draft "producer notes" a Video Overview pauses on for review.

    Produced when a video is generated with ``review_notes=True`` (the web UI
    "Review producer notes" toggle). While the artifact sits in
    ``ARTIFACT_PENDING_REVIEW`` (status code 6) the listing row carries the
    notes; :meth:`ArtifactsAPI.proceed_producer_notes` resumes generation,
    optionally with feedback, after which the server clears them.

    Attributes:
        summary: One-line description of the planned visual treatment (the
            first notes entry), or ``None`` when absent.
        beats: The planned narrative beats in order. Entries may contain
            Markdown bold (``**Title**: ...``) exactly as the server wrote them.
        card_json: The raw JSON string of the web UI's outline card
            (``CoOutlinerCard``: title, description, items, feedback flags), kept
            verbatim for callers that want the UI's own structure. ``None`` when
            absent. Its schema is undocumented and may change.
    """

    summary: str | None = None
    beats: tuple[str, ...] = ()
    card_json: str | None = None

    @property
    def items(self) -> tuple[str, ...]:
        """Every notes entry in order: the summary (when present) then the beats."""
        return ((self.summary,) if self.summary is not None else ()) + self.beats


@dataclass
class Artifact:
    """Represents a NotebookLM artifact (studio content).

    Artifacts are AI-generated content like Audio Overviews, Video Overviews,
    Reports, Quizzes, Flashcards, Mind Maps, Infographics, Slide Decks, and
    Data Tables.

    Attributes:
        id: Unique artifact identifier.
        title: Artifact title.
        kind: Artifact type as ArtifactType enum (str enum, comparable to strings).
        status: Processing status code — see :class:`ArtifactStatus` for the
            code-to-meaning table. Prefer :attr:`status_str` or the ``is_*``
            predicates over comparing the raw integer.
        created_at: When the artifact was created.
        url: Download URL (if available). For slide decks this is the PDF URL
            only — PPTX is fetched separately via ``download_slide_deck(output_format="pptx")``.

    Example:
        artifact.kind == ArtifactType.AUDIO  # True
        artifact.kind == "audio"             # Also True (str enum)
        f"Type: {artifact.kind}"             # "Type: audio"
    """

    id: str
    title: str
    _artifact_type: int = field(repr=False)  # ArtifactTypeCode enum value
    status: int  # ArtifactStatus code; read via .status_str / .is_*, not by integer
    created_at: datetime | None = None
    url: str | None = None
    _variant: int | None = field(
        default=None, repr=False
    )  # For type 4: 1=flashcards, 2=quiz, 4=interactive_mind_map
    #: The free-text prompt this artifact was generated from, or ``None`` (e.g. a
    #: note-backed mind map, or a type whose prompt slot is absent). Decoded from
    #: the listing row so a listing surfaces it without a per-artifact fetch
    #: (#1925). ``None`` on prompt-position drift — the read is guarded so a
    #: reshaped payload never breaks ``artifacts.list``.
    generation_prompt: str | None = None
    #: Every streaming/download URL returned for an audio or video artifact.
    #: The historical :attr:`url` remains the preferred single URL.
    media_urls: tuple[ArtifactMedia, ...] = ()
    #: Audio/video duration in seconds, including the nanosecond fraction.
    duration_seconds: float | None = None
    #: Rendered slides with image dimensions, alt text, and full text.
    slides: tuple[ArtifactSlide, ...] = ()
    #: Rendered infographics with image dimensions, alt text, and full text.
    infographics: tuple[ArtifactInfographic, ...] = ()
    #: Backend report-kind label (for example ``"Concept Explanation"``).
    #: Unknown labels are retained verbatim rather than collapsed.
    report_kind: str | None = None
    #: Source IDs used to generate this artifact, in backend order.
    source_ids: tuple[str, ...] = ()
    #: Last server-side modification time, distinct from :attr:`created_at`.
    last_modified_at: datetime | None = None
    #: Artifact revision etag, when returned by the listing RPC.
    etag: str | None = None
    #: Per-user audio resume or flashcard study state.
    user_state: ArtifactUserState | None = None
    #: Draft producer notes awaiting review (Video Overviews generated with
    #: ``review_notes=True`` while status is ``pending_review``), else ``None``.
    producer_notes: ProducerNotes | None = None

    @property
    def kind(self) -> ArtifactType:
        """Get artifact type as ArtifactType enum.

        Returns:
            ArtifactType enum member. Returns ArtifactType.UNKNOWN for
            unrecognized type codes (with a warning on first occurrence).
        """
        return _map_artifact_kind(self._artifact_type, self._variant)

    @classmethod
    def from_api_response(cls, data: list[Any]) -> Artifact:
        """Parse artifact from API response.

        .. deprecated:: 0.9.0
           Use ``client.artifacts`` typed APIs. Raw Web row decoding has no
           supported public replacement.

        Position knowledge for ``id`` / ``title`` / ``type`` / ``status``
        / ``variant`` / ``timestamp`` lives in
        :class:`notebooklm._web.rows.artifacts.ArtifactRow`. This factory wraps
        the raw row in an adapter and reads through its typed properties,
        so any wire-shape change touches the adapter constants only.

        URL extraction reads through :class:`ArtifactRow`; the private
        ``_extract_artifact_url`` helper remains only as a compatibility
        shim for downstream private imports.
        """
        warn_registered_deprecation("artifact_from_api_response")
        from .._web.rows.artifacts import decode_artifact

        return decode_artifact(cls, data)

    @classmethod
    def from_mind_map(cls, data: list[Any]) -> Artifact | None:
        """Parse artifact from mind map data (stored in notes system).

        .. deprecated:: 0.9.0
           Use ``client.artifacts`` typed APIs. Raw Web row decoding has no
           supported public replacement.

        Mind map structure:
        [
            "mind_map_id",
            [
                "mind_map_id",           # [1][0]: ID
                "JSON_content",          # [1][1]: Mind map JSON
                [1, "user_id", [ts, ns]],  # [1][2]: Metadata
                None,                    # [1][3]
                "title"                  # [1][4]: Title
            ]
        ]

        Deleted/cleared mind map: ["id", None, 2]

        Mind-map rows ARE note-system rows (they come from
        ``GET_NOTES_AND_MIND_MAPS``), so the id slot, the title, and the
        deleted-tombstone predicate are read through
        :class:`notebooklm._web.rows.notes.NoteRow` — position knowledge
        lives in the adapter, not here. A ``None`` content slot *without* the
        recognised ``[id, None, 2]`` tombstone is sentinel drift (a deleted
        mind map would otherwise silently leak as live): it logs a WARNING and
        conservatively keeps the historical treat-as-live fallthrough.

        Returns:
            Artifact object, or None for the note-system delete tombstone
            ``[id, None, 2]``.
        """
        warn_registered_deprecation("artifact_from_mind_map")
        from .._web.rows.artifacts import decode_mind_map_artifact

        return decode_mind_map_artifact(cls, data)

    @property
    def is_completed(self) -> bool:
        """Check if artifact generation is complete (status=COMPLETED)."""
        return self.status == ArtifactStatus.COMPLETED

    @property
    def is_processing(self) -> bool:
        """Check if artifact is actively being generated (status=PROCESSING, code 2).

        Distinct from :attr:`is_pending`, which reports the earlier
        "row created, worker not started" phase. Before issue #2127 the two
        wire codes were transposed, so this answered ``False`` for an artifact
        that was in fact mid-generation.
        """
        return self.status == ArtifactStatus.PROCESSING

    @property
    def is_pending(self) -> bool:
        """Check if artifact is queued and not yet started (status=PENDING, code 1)."""
        return self.status == ArtifactStatus.PENDING

    @property
    def is_scheduled(self) -> bool:
        """Check if generation is deferred until a server-selected time."""
        return self.status == ArtifactStatus.SCHEDULED

    @property
    def is_failed(self) -> bool:
        """Check if artifact generation failed (status=FAILED)."""
        return self.status == ArtifactStatus.FAILED

    @property
    def is_pending_review(self) -> bool:
        """Check if generation is paused awaiting producer-notes review (code 6).

        Observed for Video Overviews generated with ``review_notes=True``; the
        draft notes are on :attr:`producer_notes`. Resume with
        :meth:`ArtifactsAPI.proceed_producer_notes`.
        """
        return self.status == ArtifactStatus.PENDING_REVIEW

    @property
    def status_str(self) -> str:
        """Get human-readable status string.

        Returns:
            "pending", "in_progress", "completed", "failed", "suggested",
            "pending_review", "scheduled", or "unknown". See :class:`ArtifactStatus` for the
            code-to-string table.
        """
        return artifact_status_to_str(self.status)

    @property
    def is_quiz(self) -> bool:
        """Check if this is a quiz (type 4, variant 2)."""
        return self._artifact_type == ArtifactTypeCode.QUIZ.value and self._variant == QUIZ_VARIANT

    @property
    def is_flashcards(self) -> bool:
        """Check if this is flashcards (type 4, variant 1)."""
        return (
            self._artifact_type == ArtifactTypeCode.QUIZ.value
            and self._variant == FLASHCARDS_VARIANT
        )

    @property
    def is_interactive_mind_map(self) -> bool:
        """Whether this is an interactive (studio-artifact) mind map.

        Interactive mind maps are studio artifacts in the type-4 family
        (``type 4 / variant 4``), as opposed to note-backed mind maps which
        the library surfaces using the genuine backend mind-map code 5. Both
        report ``kind == ArtifactType.MIND_MAP``; this distinguishes the backing.
        """
        return (
            self._artifact_type == ArtifactTypeCode.QUIZ.value
            and self._variant == INTERACTIVE_MIND_MAP_VARIANT
        )

    @property
    def is_unclassified_type4(self) -> bool:
        """Whether this is a type-4 artifact whose variant slot is not yet populated.

        A just-created interactive mind map (or quiz/flashcards) is a type-4
        (QUIZ-family) artifact, but the variant code at ``[9][1][0]`` may read
        ``None`` for a brief window after creation before the options block
        fills in. During that window the row is neither classifiable as
        interactive-mind-map nor quiz/flashcards. Callers that resolved a
        concrete id (e.g. ``MindMapsAPI._find_interactive`` after
        ``CREATE_ARTIFACT``) use this to id-match the settling artifact rather
        than degrading to a placeholder (issue #1270).
        """
        return self._artifact_type == ArtifactTypeCode.QUIZ.value and self._variant is None

    @property
    def report_subtype(self) -> str | None:
        """Get the report subtype for type 2 artifacts.

        Returns:
            'briefing_doc', 'study_guide', 'blog_post', 'report', or None if
            not a report.
        """
        if self._artifact_type != ArtifactTypeCode.REPORT.value:
            return None
        title_lower = self.title.lower()
        if title_lower.startswith("briefing doc"):
            return "briefing_doc"
        elif title_lower.startswith("study guide"):
            return "study_guide"
        elif title_lower.startswith("blog post"):
            return "blog_post"
        return "report"

    @property
    def report_format(self) -> ReportFormat | None:
        """Mapped :class:`ReportFormat` for a known backend report kind.

        Unknown report-kind labels remain available on :attr:`report_kind` and
        return ``None`` here, providing a graceful path for future backend
        additions without pretending they are ``CUSTOM``.
        """
        if self._artifact_type != ArtifactTypeCode.REPORT.value or self.report_kind is None:
            return None
        return _REPORT_KIND_MAP.get(self.report_kind)


@dataclass(frozen=True)
class ArtifactListingFailure:
    """Bounded diagnostic for one unavailable aggregate-listing component.

    Backend producers retain only the component identifier, exception type,
    and a fixed sanitized message. Raw exceptions, response bodies, and signed
    URLs are deliberately excluded from this public result.
    """

    component: ArtifactListingComponent
    error_type: str
    message: str


@dataclass(frozen=True)
class ArtifactListing:
    """Artifacts returned by an aggregate read plus its completeness evidence."""

    items: tuple[Artifact, ...]
    is_complete: bool
    failures: tuple[ArtifactListingFailure, ...] = ()


class ArtifactLookupStatus(str, Enum):
    """Evidence-qualified result state for :meth:`ArtifactsAPI.lookup`."""

    FOUND = "found"
    MISSING = "missing"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ArtifactLookup:
    """Authoritative exact artifact lookup result.

    ``FOUND`` always carries :attr:`artifact`. ``MISSING`` means every relevant
    backing was read successfully. ``UNKNOWN`` means absence could not be
    established and carries the bounded component failures that prevented it.
    """

    status: ArtifactLookupStatus
    artifact: Artifact | None = None
    failures: tuple[ArtifactListingFailure, ...] = ()

    @property
    def is_found(self) -> bool:
        """Whether an exact artifact was found."""
        return self.status is ArtifactLookupStatus.FOUND

    @property
    def is_missing(self) -> bool:
        """Whether complete reads established absence."""
        return self.status is ArtifactLookupStatus.MISSING

    @property
    def is_unknown(self) -> bool:
        """Whether an unavailable backing prevented an absence decision."""
        return self.status is ArtifactLookupStatus.UNKNOWN


class GenerationState(str, Enum):
    """The status string of an artifact generation task.

    A ``str`` enum so existing string comparisons (``status == "completed"``),
    membership checks, ``json.dumps``, ``f"{status}"``, and ``str(status)`` all
    keep working unchanged. Member names map 1:1 onto the historical status
    strings emitted by the poll/wait loops.
    """

    # poll-set: emitted by poll_status() / the generation parsers
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    NOT_FOUND = "not_found"
    UNKNOWN = "unknown"
    # Rare backend states, modeled so they stay distinguishable from UNKNOWN
    # (issue #2127). Neither says generation finished, so :attr:`is_terminal` is
    # False for both and every waiter keeps waiting — exactly as they behaved
    # when both decoded to ``"unknown"``. That is a statement about how this
    # library handles them, not a claim about what the backend means by code 6.
    #
    # SUGGESTED has no producer *today*: ``ArtifactListingService.list_raw``
    # unconditionally sends the server-side ``NOT artifact.status =
    # "ARTIFACT_STATUS_SUGGESTED"`` filter, and every row that reaches a poll
    # comes from that one call, so code 5 cannot reach ``poll_status``. (The
    # CREATE_ARTIFACT / RETRY_ARTIFACT kickoff parsers decode ``row[4]`` without
    # going through ``list_raw``, but the backend does not answer those with a
    # suggestion row.) It is modeled anyway as defence in depth: if the filter
    # is ever dropped or the backend stops honouring it, a suggestion row
    # surfaces as ``"suggested"`` rather than silently as ``"unknown"``. The
    # filter's presence is itself pinned by
    # ``tests/integration/test_artifacts_integration.py`` (exact LIST_ARTIFACTS
    # params), so this member's premise cannot rot unnoticed.
    SUGGESTED = "suggested"
    # PENDING_REVIEW mirrors backend ``ARTIFACT_PENDING_REVIEW`` and is NOT
    # related to PENDING above despite the shared prefix — that collision comes
    # from the backend's own spelling, which we keep so the member stays
    # greppable against the recovered enum dump. Observed (web UI capture
    # 2026-11-28) as the pause a Video Overview generated with
    # ``review_notes=True`` sits in while its producer notes await review; it
    # stays non-terminal because generation resumes after
    # ``proceed_producer_notes``. The poll loop nevertheless *returns* on it
    # (see ``ArtifactPollingService._run_poll_loop``) since nothing changes
    # until the caller acts.
    PENDING_REVIEW = "pending_review"
    SCHEDULED = "scheduled"
    # Legacy client-synthesized outcome; retained for compatibility, no longer emitted.
    REMOVED = "removed"

    @property
    def is_terminal(self) -> bool:
        """Whether generation reached an end state and will not change again.

        The reference definition of the terminal/still-running partition. The
        REST poll route consults it via :attr:`GenerationStatus.is_terminal`,
        and callers can use it instead of enumerating members themselves.
        Anything *not* terminal means "keep waiting": that is why the rare
        states ``SUGGESTED``, ``PENDING_REVIEW``, ``SCHEDULED`` and the
        long-standing ``UNKNOWN`` all answer ``False`` — none of them says
        generation finished, so treating them as terminal would abandon a task
        that is still running.

        Two other sites classify terminality independently, both deliberately
        and both pinned in agreement with this property by
        ``tests/unit/test_generation_state.py``:

        * the client-side poll loop stops on ``is_complete or is_failed``,
          because legacy ``REMOVED`` is retained for compatibility but is never
          emitted by ``poll_status`` or synthesized by the loop;
        * ``_app.generate_retry.generation_outcome_from_status`` duck-types over
          the ``is_*`` predicates so it can accept non-``GenerationStatus``
          payloads, which rules out calling this property at all.

        ``NOT_FOUND`` is deliberately non-terminal too, but it is *not*
        interchangeable with the others: it is a transport-level absence (the
        post-create lag, or a delisting) rather than a generation outcome, and
        ``wait_for_completion`` keeps polling until completion, explicit failure,
        or timeout. Consumers that must distinguish "absent" from "still
        working" test :attr:`GenerationStatus.is_not_found` explicitly.

        Defined so a member added later is non-terminal by default — the safe
        side, since the cost of waiting on a finished task is a wasted poll
        while the cost of finalizing a running one is a lost result.
        """
        return self in (
            GenerationState.COMPLETED,
            GenerationState.FAILED,
            GenerationState.REMOVED,
        )

    def __str__(self) -> str:
        # Keep str(member) == member.value (e.g. "completed", not
        # "GenerationState.COMPLETED") so display/serialization is unchanged.
        return self.value

    def __repr__(self) -> str:
        # Keep repr(member) == repr(member.value) so console.print(status)
        # of a GenerationStatus dataclass renders identically to the old
        # plain-string field.
        return repr(self.value)


#: The terminal members, derived from :attr:`GenerationState.is_terminal` so the
#: partition is defined once.
#:
#: Lookup into this set is by *hash*, unlike every other ``is_*`` predicate on
#: :class:`GenerationStatus` (which compare with ``==``). It still accepts a
#: plain ``str`` status because ``str`` precedes ``Enum`` in ``GenerationState``'s
#: MRO, so ``str.__hash__`` wins over ``Enum.__hash__`` — the latter hashes the
#: member *name* (``"COMPLETED"``) and would break lookups by value. Reordering
#: the bases would leave every ``==``-based predicate working and break only this
#: one, so the mechanism is pinned directly in
#: ``tests/unit/test_generation_state.py``, not just described here.
_TERMINAL_GENERATION_STATES: Final[frozenset[GenerationState]] = frozenset(
    state for state in GenerationState if state.is_terminal
)


def _status_from_code(
    code: int | None, *, none_status: GenerationState = GenerationState.PENDING
) -> GenerationState:
    """Map an API status code to a :class:`GenerationState` member.

    ``None`` (no status reported yet) maps to ``none_status`` (``PENDING`` by
    default). Any recognized code maps via :func:`artifact_status_to_str`;
    unrecognized codes funnel to ``GenerationState.UNKNOWN``.

    The range pin in ``tests/unit/test_generation_state.py`` proves that every
    string ``artifact_status_to_str`` can return is a defined member today, so
    the ``GenerationState(...)`` call cannot raise. The ``ValueError`` guard is
    pure defense-in-depth against future schema drift (a new entry added to
    ``_ARTIFACT_STATUS_MAP`` without a matching member): rather than blowing up
    a poll loop, an unmapped string degrades to ``UNKNOWN``, mirroring
    ``artifact_status_to_str``'s own "unknown for unrecognized codes" contract.
    """
    if code is None:
        return none_status
    try:
        return GenerationState(artifact_status_to_str(code))
    except ValueError:  # pragma: no cover - unreachable today (range pin), future-drift guard
        return GenerationState.UNKNOWN


@dataclass
class GenerationStatus:
    """Status of an artifact generation task.

    Note: task_id and artifact_id are the same identifier. The API returns a single
    ID when generation starts, which is used both for polling the task status during
    generation and as the artifact's ID once complete. We use 'task_id' here to
    emphasize its role in tracking the generation task.
    """

    task_id: str  # Same as artifact_id - used for polling and becomes Artifact.id
    # One of the :class:`GenerationState` values — see that enum for the full set.
    # Typed as GenerationState, but stays raw-string-permissive: instances built
    # with a plain str keep working (the .is_* predicates compare with ==).
    status: GenerationState
    url: str | None = None
    error: str | None = None
    error_code: str | None = None  # e.g., "USER_DISPLAYABLE_ERROR" for rate limits
    metadata: dict[str, Any] | None = None

    @property
    def is_complete(self) -> bool:
        """Check if generation is complete."""
        return self.status == "completed"

    @property
    def is_failed(self) -> bool:
        """Check if generation failed."""
        return self.status == "failed"

    @property
    def is_pending(self) -> bool:
        """Check if generation is pending."""
        return self.status == "pending"

    @property
    def is_in_progress(self) -> bool:
        """Check if generation is in progress."""
        return self.status == "in_progress"

    @property
    def is_scheduled(self) -> bool:
        """Check if generation is deferred until a server-selected time."""
        return self.status == "scheduled"

    @property
    def is_pending_review(self) -> bool:
        """Check if generation is paused awaiting producer-notes review.

        Not terminal (generation resumes after
        :meth:`ArtifactsAPI.proceed_producer_notes`), but
        ``wait_for_completion`` returns on it because nothing will change until
        the caller acts.
        """
        return self.status == "pending_review"

    @property
    def is_not_found(self) -> bool:
        """Check if the artifact was not found in the poll response.

        This status is set by ``poll_status()`` when the artifact ID is
        absent from the artifact list. A ``pending`` artifact is listed and
        queued; ``not_found`` is unresolved and can reflect delayed visibility
        or deletion. It does not establish removal or a quota rejection.
        ``wait_for_completion`` keeps polling the original ID until completion,
        explicit failure, or timeout.
        """
        return self.status == "not_found"

    @property
    def is_removed(self) -> bool:
        """Check for the legacy client-synthesized removal status.

        Retained for compatibility with stored statuses and older callers.
        ``wait_for_completion`` no longer infers this outcome from listing
        absence; unresolved artifacts remain ``not_found`` until timeout.
        """
        return self.status == "removed"

    @property
    def is_terminal(self) -> bool:
        """Whether generation ended — ``completed``, ``failed``, or ``removed``.

        The one predicate to branch on for "should I keep polling?". Everything
        else means keep waiting, including ``not_found`` (a transport-level
        absence, not an outcome) and the rare ``suggested`` / ``pending_review``
        states, as well as deferred ``scheduled`` artifacts.

        Delegates to :attr:`GenerationState.is_terminal`, so a state added to
        that enum later is non-terminal here too — the safe default. Like its
        sibling predicates this compares by value, so it works on an instance
        built with a plain ``str`` status.
        """
        return self.status in _TERMINAL_GENERATION_STATES

    @property
    def is_rate_limited(self) -> bool:
        """Check if generation failed due to rate limiting or quota exceeded.

        Returns True when the API rejected the request, typically due to
        too many requests or quota exhaustion. Legacy ``removed`` statuses still
        participate in error-code/message matching for compatibility. Current
        polling never fabricates quota evidence from listing absence.
        """
        if not (self.is_failed or self.is_removed):
            return False

        # Prefer structured error code when available
        if self.error_code == "USER_DISPLAYABLE_ERROR":
            return True

        # Fall back to string matching for backwards compatibility
        if self.error is not None:
            error_lower = self.error.lower()
            return (
                "rate limit" in error_lower
                or "quota" in error_lower
                or "limit exceeded" in error_lower
            )

        return False


@dataclass
class ReportSuggestion:
    """AI-suggested report format based on notebook sources."""

    title: str
    description: str
    prompt: str
    audience_level: int = 2  # 1=beginner, 2=advanced

    @classmethod
    def from_api_response(cls, data: dict[str, Any]) -> ReportSuggestion:
        """Parse a dict item from get_suggested_report_formats()."""
        return cls(
            title=data.get("title", ""),
            description=data.get("description", ""),
            prompt=data.get("prompt", ""),
            audience_level=data.get("audience_level", 2),
        )


@dataclass(frozen=True)
class CopiedArtifact:
    """One ``CopyArtifactsAsync`` outcome: an original artifact id and its copy.

    Returned by :meth:`ArtifactsAPI.copy`. The backend answers with a mapping
    from each requested artifact id to the full new :class:`Artifact` row in
    the target notebook (title, type, sources, status and content all present),
    so no follow-up listing is needed to learn the new id.

    Attributes:
        original_id: The id of the artifact that was copied.
        artifact: The new artifact row in the target notebook.
    """

    original_id: str
    artifact: Artifact

    def __post_init__(self) -> None:
        if not self.original_id:
            raise ValueError("CopiedArtifact.original_id must not be empty")
        if not self.artifact.id:
            raise ValueError("CopiedArtifact.artifact must carry the new artifact id")


@dataclass(frozen=True)
class CustomizationChoice:
    """One selectable format in a Studio "Customize" dialog.

    ``code`` is the wire integer the corresponding generation option enum
    carries (:class:`AudioFormat` for audio, :class:`VideoFormat` for video,
    :class:`SlideDeckFormat` for slide decks); ``title`` / ``description`` are
    the labels the web UI shows beside it.
    """

    code: int
    title: str
    description: str


@dataclass(frozen=True)
class ReportPreset:
    """One preset report format offered by the Studio report dialog.

    Field names follow the recovered ``TailoredReportTypeOption`` message
    (``reportType`` / ``reportDescription`` / ``reportDirective``) rather than
    :class:`ReportSuggestion`'s ``title`` / ``prompt``: a preset is a fixed
    server-side template, not a per-notebook AI suggestion, and keeping the wire
    vocabulary lines the type up one-to-one with the proto and evidence docs.

    Attributes:
        report_type: The preset's display name (e.g. ``"Briefing Doc"``).
        description: One-line description shown under the name.
        directive: The full generation prompt the preset expands to — a
            ready-to-send ``custom_prompt`` for :meth:`ArtifactsAPI.generate_report`.
    """

    report_type: str
    description: str
    directive: str


@dataclass(frozen=True)
class ArtifactCustomizationChoices:
    """The Studio customization option tables served to this account.

    Returned by :meth:`ArtifactsAPI.get_customization_choices`
    (``GetArtifactCustomizationChoices``). The table is account-level: the
    server ignores which notebook it is asked about. Each list is served in the
    UI's display order. It is an availability table, not an exhaustive enum
    manifest; dedicated options such as cinematic video may be omitted even
    though their public wire format remains supported.

    Attributes:
        audio: Audio Overview formats (codes match :class:`AudioFormat`).
        video: Video Overview formats (codes match :class:`VideoFormat`).
        slide_deck: Slide-deck formats (codes match :class:`SlideDeckFormat`).
        reports: Report presets with their full generation directives.
    """

    audio: tuple[CustomizationChoice, ...] = ()
    video: tuple[CustomizationChoice, ...] = ()
    slide_deck: tuple[CustomizationChoice, ...] = ()
    reports: tuple[ReportPreset, ...] = ()


@dataclass(frozen=True)
class ArtifactCreationCapability:
    """Read-only implementation support for one artifact creation family.

    This describes client/backend encoding support, never account entitlement or
    an upstream availability guarantee. ``limitations`` records intentional
    backend differences without pretending that unsupported options are sent.
    """

    family: str
    supported_options: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
