"""Encode normalized artifact domain requests into Web protocol fields only."""

from __future__ import annotations

from typing import Any

from typing_extensions import assert_never

from ..._artifact import creation_normalized as n
from ..._types.enums import INTERACTIVE_MIND_MAP_VARIANT, ArtifactTypeCode, VideoFormat, VideoStyle
from ...rpc import nest_source_ids
from .artifacts import _artifact_client_options


#: ``params`` index of the producer-notes review flag (``[1]``).
_REVIEW_NOTES_SLOT = 5
#: ``params`` index of the deferred-generation flag (``[True]``).
_DEFERRED_GENERATION_SLOT = 6


def _image_option(request: n.NormalizedQuiz | n.NormalizedFlashcards) -> list[Any] | None:
    """``image_option { disabled_source_images }`` or ``None`` when not requested."""
    if request.disabled_source_images is None:
        return None
    return [request.disabled_source_images]


def _quiz_options(request: n.NormalizedQuiz) -> list[Any]:
    """Positional ``QuizGenerationOptions``: quantity, difficulty, -, avoid-types, image option."""
    head: list[Any] = [request.quantity_code, request.difficulty_code]
    avoid = list(request.avoid_question_type_codes) or None
    image = _image_option(request)
    if image is not None:
        return [*head, None, avoid, image]
    if avoid is not None:
        return [*head, None, avoid]
    return head


def _flashcards_options(request: n.NormalizedFlashcards) -> list[Any]:
    """Positional ``FlashcardsGenerationOptions``: quantity, difficulty, image option."""
    head: list[Any] = [request.quantity_code, request.difficulty_code]
    image = _image_option(request)
    return head if image is None else [*head, image]


def encode_creation(request: n.NormalizedArtifactCreationRequest) -> tuple[list[Any], str]:
    sources = nest_source_ids(list(request.source_ids), 2)
    double = nest_source_ids(list(request.source_ids), 1)
    if isinstance(request, n.NormalizedAudio):
        kind, slot, label = ArtifactTypeCode.AUDIO.value, 6, "audio"
        config: Any = [
            None,
            [
                request.instructions,
                request.length_code,
                None,
                double,
                request.language,
                None,
                request.format_code,
            ],
        ]
    elif isinstance(request, n.NormalizedVideo):
        kind, slot, label = ArtifactTypeCode.VIDEO.value, 8, "video"
        video = [
            double,
            request.language,
            request.instructions,
            None,
            request.format_code,
            None if request.style_code == VideoStyle.CUSTOM.value else request.style_code,
        ]
        if request.style_code == VideoStyle.CUSTOM.value and request.style_prompt:
            video.append(request.style_prompt)
        config = [None, None, video]
    elif isinstance(request, n.NormalizedCinematicVideo):
        kind, slot, label = ArtifactTypeCode.VIDEO.value, 8, "cinematic video"
        config = [
            None,
            None,
            [double, request.language, request.instructions, None, VideoFormat.CINEMATIC.value],
        ]
    elif isinstance(request, n.NormalizedReport):
        kind, slot, label = ArtifactTypeCode.REPORT.value, 7, "report"
        config = [
            None,
            [
                request.title,
                request.description,
                None,
                double,
                request.language,
                request.directive,
                None,
                True,
            ],
        ]
    elif isinstance(request, n.NormalizedQuiz):
        kind, slot, label = ArtifactTypeCode.QUIZ_FLASHCARD.value, 9, "quiz"
        config = [
            None,
            [
                2,
                None,
                request.instructions,
                request.language,
                None,
                None,
                None,
                _quiz_options(request),
            ],
        ]
    elif isinstance(request, n.NormalizedFlashcards):
        kind, slot, label = ArtifactTypeCode.QUIZ_FLASHCARD.value, 9, "flashcards"
        config = [
            None,
            [
                1,
                None,
                request.instructions,
                request.language,
                None,
                None,
                _flashcards_options(request),
            ],
        ]
    elif isinstance(request, n.NormalizedInteractiveMindMap):
        kind, slot, label = ArtifactTypeCode.QUIZ_FLASHCARD.value, 9, "mind_map"
        config = [
            None,
            [INTERACTIVE_MIND_MAP_VARIANT, None, request.instructions]
            if request.instructions
            else [INTERACTIVE_MIND_MAP_VARIANT],
        ]
    elif isinstance(request, n.NormalizedInfographic):
        kind, slot, label = ArtifactTypeCode.INFOGRAPHIC.value, 14, "infographic"
        config = [
            [
                request.instructions,
                request.language,
                None,
                request.orientation_code,
                request.detail_code,
                request.style_code,
            ]
        ]
    elif isinstance(request, n.NormalizedSlideDeck):
        kind, slot, label = ArtifactTypeCode.SLIDE_DECK.value, 16, "slide deck"
        config = [
            [request.instructions, request.language, request.format_code, request.length_code]
        ]
    elif isinstance(request, n.NormalizedDataTable):
        kind, slot, label = ArtifactTypeCode.DATA_TABLE.value, 18, "data table"
        config = [None, [request.instructions, request.language]]
    else:
        assert_never(request)
    descriptor: list[Any] = [None, None, kind, sources]
    descriptor.extend([None] * (slot - len(descriptor)))
    descriptor.append(config)
    params: list[Any] = [_artifact_client_options(), request.notebook_id, descriptor]
    # Optional trailing CreateArtifactRequest slots, keyed by params index.
    trailing: dict[int, Any] = {}
    if isinstance(request, n.NormalizedVideo) and request.review_notes:
        # Web UI "Review producer notes" toggle (capture 2026-11-28): the
        # request carried ``[opts, nb, descriptor, None, None, [1]]``. Only
        # review-alone was observed; composing it with ``later`` (slot 6) is
        # inferred from the two independent captures.
        # See docs/android/producer-notes-evidence.md.
        trailing[_REVIEW_NOTES_SLOT] = [1]
    if (
        isinstance(
            request,
            (
                n.NormalizedAudio,
                n.NormalizedVideo,
                n.NormalizedReport,
                n.NormalizedQuiz,
                n.NormalizedFlashcards,
                n.NormalizedInfographic,
                n.NormalizedSlideDeck,
            ),
        )
        and request.later
    ):
        # CreateArtifactRequest #7 wraps the deferred-generation bool at #1.
        # See docs/android/deferred-audio-generation-evidence.md.
        trailing[_DEFERRED_GENERATION_SLOT] = [True]
    if trailing:
        params.extend([None] * (max(trailing) + 1 - len(params)))
        for slot, value in trailing.items():
            params[slot] = value
    return params, label
