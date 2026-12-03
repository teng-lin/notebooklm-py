"""Temporary release diagnostic for anonymous CI quota and reset times."""

from collections.abc import Callable

from notebooklm import NotebookLMClient
from notebooklm.types import UsageActionKind


async def emit_quota_snapshot(client: NotebookLMClient, emit: Callable[[str], object]) -> None:
    try:
        summary = await client.settings.get_usage()
    except Exception as exc:
        emit(f"QUOTA_SNAPSHOT unavailable={type(exc).__name__}")
        return
    action = summary.action(UsageActionKind.QNA)
    emit(
        f"QUOTA_SNAPSHOT status={summary.status.value} chat_available={None if action is None else action.has_sufficient_quota}"
    )
    for window in summary.windows:
        emit(
            f"QUOTA_SNAPSHOT window={window.kind.name} used={window.used_percent:g}% "
            f"resets_at={window.resets_at.isoformat()}"
        )
