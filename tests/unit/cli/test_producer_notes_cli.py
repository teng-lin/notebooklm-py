"""CLI coverage for Video Overview producer-notes review.

``generate video --review-notes``, ``artifact notes`` and ``artifact proceed``
(human and ``--json`` output). Network-free: the client is the shared mock.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from click.testing import CliRunner

import notebooklm.auth as auth_module
from notebooklm.cli import helpers as helpers_module
from notebooklm.notebooklm_cli import cli
from notebooklm.types import (
    Artifact,
    ArtifactLookup,
    ArtifactLookupStatus,
    GenerationStatus,
    ProducerNotes,
)

from .conftest import create_mock_client, inject_client

_ART = "art_123"
_NOTES = ProducerNotes(
    summary="Scrubbed one-line summary.",
    beats=("**Scrubbed beat 1**: first [bracketed] beat.", "**Scrubbed beat 2**: second."),
    card_json='{"title":"Scrubbed"}',
)


@pytest.fixture
def runner():
    return CliRunner()


@pytest.fixture
def mock_auth():
    with (
        patch.object(helpers_module, "load_auth_from_storage") as mock,
        patch.object(auth_module, "fetch_tokens_with_domains", new_callable=AsyncMock) as fetch,
    ):
        mock.return_value = {"SID": "test"}
        fetch.return_value = ("csrf", "session")
        yield mock


def _client_with(artifact: Artifact) -> MagicMock:
    client = create_mock_client()
    client.artifacts.list = AsyncMock(return_value=[artifact])
    client.artifacts.lookup = AsyncMock(
        return_value=ArtifactLookup(ArtifactLookupStatus.FOUND, artifact=artifact)
    )
    return client


def _video(status: int, notes: ProducerNotes | None) -> Artifact:
    return Artifact(
        id=_ART, title="Scrubbed video", _artifact_type=3, status=status, producer_notes=notes
    )


# ---------------------------------------------------------------------------
# generate video --review-notes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("json_output", [False, True])
def test_generate_video_review_notes_passes_the_flag(runner, mock_auth, json_output):
    client = create_mock_client()
    client.artifacts.generate_video = AsyncMock(
        return_value=GenerationStatus(task_id="task_v", status="pending")
    )
    args = ["generate", "video", "-n", "nb_123", "--review-notes", "--format", "short"]
    if json_output:
        args.append("--json")
    result = runner.invoke(cli, args, obj=inject_client(client))

    assert result.exit_code == 0, result.output
    assert client.artifacts.generate_video.await_args.kwargs["review_notes"] is True
    if json_output:
        assert json.loads(result.output) == {"task_id": "task_v", "status": "pending"}


def test_generate_video_without_review_notes_omits_the_kwarg(runner, mock_auth):
    client = create_mock_client()
    client.artifacts.generate_video = AsyncMock(
        return_value=GenerationStatus(task_id="task_v", status="pending")
    )
    result = runner.invoke(cli, ["generate", "video", "-n", "nb_123"], obj=inject_client(client))

    assert result.exit_code == 0, result.output
    assert "review_notes" not in client.artifacts.generate_video.await_args.kwargs


@pytest.mark.parametrize("json_output", [False, True])
def test_generate_video_review_notes_wait_stops_at_pending_review(runner, mock_auth, json_output):
    client = create_mock_client()
    client.artifacts.generate_video = AsyncMock(
        return_value=GenerationStatus(task_id="task_v", status="pending")
    )
    client.artifacts.wait_for_completion = AsyncMock(
        return_value=GenerationStatus(task_id="task_v", status="pending_review")
    )
    args = ["generate", "video", "-n", "nb_123", "--review-notes", "--wait"]
    if json_output:
        args.append("--json")
    result = runner.invoke(cli, args, obj=inject_client(client))

    assert result.exit_code == 0, result.output
    if json_output:
        assert json.loads(result.output) == {"task_id": "task_v", "status": "pending_review"}
    else:
        assert "Producer notes ready for review" in result.output
        assert "artifact notes task_v" in result.output
        assert "artifact proceed task_v" in result.output


@pytest.mark.parametrize("args", [["video", "--format", "cinematic"], ["cinematic-video"]])
@pytest.mark.parametrize("json_output", [False, True])
def test_review_notes_rejected_for_cinematic_before_auth(runner, monkeypatch, args, json_output):
    client = create_mock_client()
    auth_load = MagicMock(side_effect=AssertionError("unsupported flags must not authenticate"))
    monkeypatch.setattr(helpers_module, "get_auth_tokens", auth_load)
    command = ["generate", *args, "-n", "nb_123", "--review-notes"]
    if json_output:
        command.append("--json")
    result = runner.invoke(cli, command, obj=inject_client(client))

    assert result.exit_code != 0
    assert "--review-notes is not supported for cinematic video" in result.output
    client.artifacts.generate_video.assert_not_called()
    auth_load.assert_not_called()
    if json_output:
        assert json.loads(result.output)["code"] == "VALIDATION_ERROR"


# ---------------------------------------------------------------------------
# artifact notes
# ---------------------------------------------------------------------------


def test_artifact_notes_prints_summary_beats_and_proceed_hint(runner, mock_auth):
    client = _client_with(_video(6, _NOTES))
    result = runner.invoke(cli, ["artifact", "notes", _ART, "-n", "nb_123"], obj=inject_client(client))

    assert result.exit_code == 0, result.output
    assert "Scrubbed one-line summary." in result.output
    # Printed verbatim (no Rich markup interpretation of the brackets).
    assert "1. **Scrubbed beat 1**: first [bracketed] beat." in result.output
    assert "2. **Scrubbed beat 2**: second." in result.output
    assert f"artifact proceed {_ART}" in result.output


def test_artifact_notes_json(runner, mock_auth):
    client = _client_with(_video(6, _NOTES))
    result = runner.invoke(
        cli, ["artifact", "notes", _ART, "-n", "nb_123", "--json"], obj=inject_client(client)
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {
        "notebook_id": "nb_123",
        "artifact_id": _ART,
        "status": "pending_review",
        "pending_review": True,
        "notes": {
            "summary": "Scrubbed one-line summary.",
            "beats": list(_NOTES.beats),
            "card_json": '{"title":"Scrubbed"}',
        },
    }


@pytest.mark.parametrize("json_output", [False, True])
def test_artifact_notes_without_notes(runner, mock_auth, json_output):
    client = _client_with(_video(2, None))
    args = ["artifact", "notes", _ART, "-n", "nb_123"]
    if json_output:
        args.append("--json")
    result = runner.invoke(cli, args, obj=inject_client(client))

    assert result.exit_code == 0, result.output
    if json_output:
        data = json.loads(result.output)
        assert data["notes"] is None
        assert data["pending_review"] is False
        assert data["status"] == "in_progress"
    else:
        assert "No producer notes to review" in result.output


def test_artifact_notes_missing_artifact_is_not_found(runner, mock_auth):
    client = _client_with(_video(6, _NOTES))
    client.artifacts.lookup = AsyncMock(
        return_value=ArtifactLookup(ArtifactLookupStatus.MISSING)
    )
    result = runner.invoke(
        cli, ["artifact", "notes", _ART, "-n", "nb_123", "--json"], obj=inject_client(client)
    )

    assert result.exit_code == 1
    assert json.loads(result.output)["code"] == "NOT_FOUND"


# ---------------------------------------------------------------------------
# artifact proceed
# ---------------------------------------------------------------------------


def _proceed_client() -> MagicMock:
    client = _client_with(_video(6, _NOTES))
    client.artifacts.proceed_producer_notes = AsyncMock(
        return_value=GenerationStatus(task_id=_ART, status="in_progress")
    )
    return client


def test_artifact_proceed_without_feedback(runner, mock_auth):
    client = _proceed_client()
    result = runner.invoke(
        cli, ["artifact", "proceed", _ART, "-n", "nb_123"], obj=inject_client(client)
    )

    assert result.exit_code == 0, result.output
    client.artifacts.proceed_producer_notes.assert_awaited_once_with("nb_123", _ART, None)
    assert "Proceeding:" in result.output


def test_artifact_proceed_with_feedback_json(runner, mock_auth):
    client = _proceed_client()
    result = runner.invoke(
        cli,
        ["artifact", "proceed", _ART, "-n", "nb_123", "--feedback", " Open with it ", "--json"],
        obj=inject_client(client),
    )

    assert result.exit_code == 0, result.output
    client.artifacts.proceed_producer_notes.assert_awaited_once_with("nb_123", _ART, "Open with it")
    assert json.loads(result.output) == {
        "task_id": _ART,
        "status": "in_progress",
        "feedback_sent": True,
    }


def test_artifact_proceed_reads_feedback_file(runner, mock_auth, tmp_path):
    feedback = tmp_path / "feedback.txt"
    feedback.write_text("Line one\nLine two\n", encoding="utf-8")
    client = _proceed_client()
    result = runner.invoke(
        cli,
        ["artifact", "proceed", _ART, "-n", "nb_123", "--feedback-file", str(feedback)],
        obj=inject_client(client),
    )

    assert result.exit_code == 0, result.output
    client.artifacts.proceed_producer_notes.assert_awaited_once_with(
        "nb_123", _ART, "Line one\nLine two"
    )


def test_artifact_proceed_rejects_both_feedback_sources(runner, mock_auth, tmp_path):
    feedback = tmp_path / "feedback.txt"
    feedback.write_text("x", encoding="utf-8")
    client = _proceed_client()
    result = runner.invoke(
        cli,
        [
            "artifact",
            "proceed",
            _ART,
            "-n",
            "nb_123",
            "--feedback",
            "y",
            "--feedback-file",
            str(feedback),
            "--json",
        ],
        obj=inject_client(client),
    )

    assert result.exit_code == 1
    assert json.loads(result.output)["code"] == "VALIDATION_ERROR"
    client.artifacts.proceed_producer_notes.assert_not_called()


@pytest.mark.parametrize(
    ("final_status", "exit_code"), [("completed", 0), ("failed", 1)]
)
def test_artifact_proceed_wait_json(runner, mock_auth, final_status, exit_code):
    client = _proceed_client()
    client.artifacts.wait_for_completion = AsyncMock(
        return_value=GenerationStatus(task_id=_ART, status=final_status, url=None)
    )
    result = runner.invoke(
        cli,
        ["artifact", "proceed", _ART, "-n", "nb_123", "--wait", "--json"],
        obj=inject_client(client),
    )

    assert result.exit_code == exit_code, result.output
    data = json.loads(result.output)
    assert data["artifact_id"] == _ART
    assert data["status"] == final_status


def test_artifact_proceed_wait_timeout(runner, mock_auth):
    client = _proceed_client()
    client.artifacts.wait_for_completion = AsyncMock(side_effect=TimeoutError)
    result = runner.invoke(
        cli,
        ["artifact", "proceed", _ART, "-n", "nb_123", "--wait", "--timeout", "5", "--json"],
        obj=inject_client(client),
    )

    assert result.exit_code == 1
    assert json.loads(result.output)["status"] == "timeout"


@pytest.mark.parametrize("json_output", [False, True])
def test_artifact_wait_treats_pending_review_as_a_successful_stop(runner, mock_auth, json_output):
    client = _client_with(_video(6, _NOTES))
    client.artifacts.wait_for_completion = AsyncMock(
        return_value=GenerationStatus(task_id=_ART, status="pending_review")
    )
    args = ["artifact", "wait", _ART, "-n", "nb_123"]
    if json_output:
        args.append("--json")
    result = runner.invoke(cli, args, obj=inject_client(client))

    assert result.exit_code == 0, result.output
    if json_output:
        assert json.loads(result.output)["status"] == "pending_review"
    else:
        assert "Producer notes ready for review" in result.output
        assert f"artifact notes {_ART}" in result.output
