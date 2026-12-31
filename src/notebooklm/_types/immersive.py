"""Source-grounded show suggestions and audio previews."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ImmersiveShow:
    """A suggested show or a custom premise for a preview."""

    title: str
    premise: str
    archetype: str | None = None
    description: str | None = None
    speakers: str | None = None
    sound: str | None = None


@dataclass(frozen=True)
class ImmersivePreview:
    """Preview bytes and playback metadata. Preview generation uses quota."""

    audio: bytes = field(repr=False)
    mime_type: str
    duration_seconds: float | None
