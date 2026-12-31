"""Closed public-input requests constructed by the artifact feature facade.

``creation_policy`` resolves these into the separate per-family frozen union in
``creation_normalized`` before calling either backend's protocol hook.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TypeAlias

from .._types.enums import (
    AudioFormat,
    AudioLength,
    ComicLength,
    ComicStyle,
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


@dataclass(frozen=True)
class _CreationRequest:
    notebook_id: str
    source_ids: tuple[str, ...]


@dataclass(frozen=True)
class AudioCreationRequest(_CreationRequest):
    language: str
    instructions: str | None
    audio_format: AudioFormat | None
    audio_length: AudioLength | None
    later: bool = False
    duration_minutes: int | None = None
    archetype: str | None = None


@dataclass(frozen=True)
class ComicCreationRequest(_CreationRequest):
    language: str
    instructions: str | None
    style: ComicStyle | None
    length: ComicLength | None
    portrait: bool


@dataclass(frozen=True)
class VideoCreationRequest(_CreationRequest):
    language: str
    instructions: str | None
    video_format: VideoFormat | None
    video_style: VideoStyle | None
    style_prompt: str | None
    later: bool = False


@dataclass(frozen=True)
class CinematicVideoCreationRequest(_CreationRequest):
    language: str
    instructions: str | None


@dataclass(frozen=True)
class ReportCreationRequest(_CreationRequest):
    report_format: ReportFormat
    language: str
    custom_prompt: str | None
    extra_instructions: str | None
    later: bool = False


@dataclass(frozen=True)
class QuizCreationRequest(_CreationRequest):
    instructions: str | None
    quantity: QuizQuantity | None
    difficulty: QuizDifficulty | None
    later: bool = False
    language: str | None = None
    question_types: tuple[QuizQuestionType, ...] | None = None
    include_images: bool | None = None


@dataclass(frozen=True)
class FlashcardsCreationRequest(QuizCreationRequest):
    pass


@dataclass(frozen=True)
class InfographicCreationRequest(_CreationRequest):
    language: str
    instructions: str | None
    orientation: InfographicOrientation | None
    detail_level: InfographicDetail | None
    style: InfographicStyle | None
    later: bool = False


@dataclass(frozen=True)
class SlideDeckCreationRequest(_CreationRequest):
    language: str
    instructions: str | None
    slide_format: SlideDeckFormat | None
    slide_length: SlideDeckLength | None
    later: bool = False


@dataclass(frozen=True)
class DataTableCreationRequest(_CreationRequest):
    language: str
    instructions: str | None


@dataclass(frozen=True)
class InteractiveMindMapCreationRequest(_CreationRequest):
    language: str
    instructions: str | None


ArtifactCreationRequest: TypeAlias = (
    AudioCreationRequest
    | ComicCreationRequest
    | VideoCreationRequest
    | CinematicVideoCreationRequest
    | ReportCreationRequest
    | QuizCreationRequest
    | FlashcardsCreationRequest
    | InfographicCreationRequest
    | SlideDeckCreationRequest
    | DataTableCreationRequest
    | InteractiveMindMapCreationRequest
)
