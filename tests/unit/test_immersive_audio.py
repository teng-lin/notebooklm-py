"""Contracts for immersive generation, show suggestions and previews."""

import pytest

from notebooklm import AudioFormat, AudioLength, ImmersiveShow
from notebooklm._app.generation_requests import build_generation_request
from notebooklm._artifact.creation import AudioCreationRequest
from notebooklm._artifact.creation_policy import (
    ANDROID_CREATION_POLICY,
    WEB_CREATION_POLICY,
    normalize_creation,
)
from notebooklm._web.params.artifacts import immersive_params
from notebooklm._web.params.creation import encode_creation
from notebooklm._web.rows.immersive import decode_preview, decode_shows
from notebooklm.exceptions import DecodingError, ValidationError


def audio(format=AudioFormat.IMMERSIVE, length=None, minutes=None, archetype=None):
    return AudioCreationRequest(
        "nb", ("s",), "en", "test", format, length, duration_minutes=minutes, archetype=archetype
    )


def test_immersive_create():
    for request, expected in [
        (audio(), [6, None, 5]),
        (audio(minutes=20, archetype="news"), [6, "news", 20]),
        (audio(AudioFormat.DEBATE), [4]),
    ]:
        args, _ = encode_creation(normalize_creation(request, WEB_CREATION_POLICY))
        assert args[2][6] == [
            None,
            ["test", 2 if expected == [4] else None, None, [["s"]], "en", None, *expected],
        ]


@pytest.mark.parametrize("policy", [WEB_CREATION_POLICY, ANDROID_CREATION_POLICY])
@pytest.mark.parametrize(
    "request_value",
    [
        audio(length=AudioLength.LONG),
        audio(minutes=3),
        audio(minutes=True),
        audio(AudioFormat.BRIEF, minutes=5),
        audio(AudioFormat.BRIEF, archetype="news"),
    ],
)
def test_bad_audio_options(policy, request_value):
    with pytest.raises(ValidationError):
        normalize_creation(request_value, policy)


def test_immersive_builder_distinguishes_default_from_omission():
    request = build_generation_request(
        "audio", notebook_id="nb", option_values={"audio_format": "immersive"}, duration_minutes=20
    )
    assert request.audio_length is None and request.duration_minutes == 20
    with pytest.raises(ValidationError):
        build_generation_request(
            "audio",
            notebook_id="nb",
            option_values={"audio_format": "immersive", "audio_length": "default"},
        )


def test_show_round_trip():
    shows = decode_shows(
        [[["show", "premise", None, ["news", [None, "host", "rain"]]], ["short", "intro"]]]
    )
    assert shows == [
        ImmersiveShow("show", "premise", "news", None, "host", "rain"),
        ImmersiveShow("short", "intro"),
    ]
    assert immersive_params("nb", ["src"], "fr")[1:] == ["nb", [["src"]], 12, None, None, "fr"]
    assert immersive_params("nb", ["src"], "fr", shows[0])[3:] == [
        "premise",
        "news",
        "fr",
        [None, "host", "rain"],
    ]
    assert len(immersive_params("nb", ["src"], "fr", shows[1])) == 6
    with pytest.raises(DecodingError):
        decode_shows([[["empty"]]])


def test_preview():
    clip = decode_preview(["SURz", "audio/mpeg", [23, 500000000]])
    assert clip.audio == b"IDs" and clip.duration_seconds == 23.5
    for value in (None, [""], ["%%%"]):
        with pytest.raises(DecodingError):
            decode_preview(value)


@pytest.mark.parametrize("option", ["instructions", "archetype"])
@pytest.mark.parametrize("policy", [WEB_CREATION_POLICY, ANDROID_CREATION_POLICY])
def test_immersive_rejects_non_text(option, policy):
    from dataclasses import replace

    with pytest.raises(ValidationError, match=option):
        normalize_creation(replace(audio(), **{option: object()}), policy)


@pytest.mark.parametrize("payload", [None, [], [None], [[]]])
def test_empty_suggestions(payload):
    assert decode_shows(payload) == []
