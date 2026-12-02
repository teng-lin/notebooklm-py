"""Centralized CLI error handling.

This module provides a context manager for consistent error handling
across all CLI commands.
"""

import json
import logging
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any, NoReturn

import click

from .._app.errors import did_you_mean_hint, unconfirmed_hint
from ..exceptions import (
    ArtifactTimeoutError,
    AuthError,
    ConfigurationError,
    NetworkError,
    NotebookLimitError,
    NotebookLMError,
    NotFoundError,
    RateLimitError,
    RPCError,
    ValidationError,
)
from ..outcomes import CommitState, operation_metadata_payload, redact_operation_text
from ..types import GrpcStatusCode, normalize_grpc_status
from ._encoding import safe_echo

logger = logging.getLogger(__name__)

# NOTE: ``click.ClickException`` / raw ``raise SystemExit`` sites outside this
# module are governed by inline marker comments
# (``# cli-input-validation: <reason>`` / ``# cli-raw-exit: <reason>``), checked
# by ``tests/_guardrails/test_error_handler_allowlist.py``. The previous
# ``ALLOWED_*_SITES`` line-number allowlists were removed in issue #1298 because
# any edit above a site shifted its line and failed CI with no behavior change.


def current_json_output(default: bool = False) -> bool:
    """Infer the active Click command's JSON-output flag, if any."""
    ctx = click.get_current_context(silent=True)
    if ctx is None:
        return default
    try:
        current: click.Context | None = ctx
        while current is not None:
            for key in ("json_output", "json"):
                value = current.params.get(key)
                if isinstance(value, bool):
                    return value
            current = current.parent
    except (AttributeError, RuntimeError):
        return default
    return default


def exit_with_code(exit_code: int = 1) -> NoReturn:
    """Canonical raw exit path for callers that already emitted their payload."""
    raise SystemExit(exit_code)


# Per-``*NotFoundError`` resource-id attribute names, in MRO order. Each
# concrete subclass stores its missing-id under exactly one of these (e.g.
# ``SourceNotFoundError.source_id``, ``NotebookNotFoundError.notebook_id``),
# so the central handler can surface the id in the ``NOT_FOUND`` JSON envelope
# the same way the per-command sites do — without importing every subclass.
_NOT_FOUND_ID_ATTRS = (
    "notebook_id",
    "source_id",
    "artifact_id",
    "note_id",
    "mind_map_id",
    "label_id",
    "collection_id",
)


def _not_found_extra(error: NotFoundError) -> dict[str, Any]:
    """Build the JSON ``extra`` block for a ``*NotFoundError`` envelope.

    Surfaces whichever resource-id attribute the concrete subclass carries
    (``source_id`` / ``artifact_id`` / ``note_id`` / ``mind_map_id`` /
    ``label_id`` / ``collection_id`` / ``notebook_id``) under both its native key
    and a generic ``id`` key, so
    automation can read the id without knowing the exact not-found subtype —
    mirroring the per-command ``source``/``artifact``/``note get`` payloads.
    Returns an empty dict when no known id attribute is present (e.g. a future
    ``*NotFoundError`` subclass); the caller drops an empty ``extra``.
    """
    extra: dict[str, Any] = {}
    for attr in _NOT_FOUND_ID_ATTRS:
        value = getattr(error, attr, None)
        if value is not None:
            extra[attr] = value
            extra["id"] = value
            break
    return extra


def _generation_status_extra(status: Any) -> dict[str, Any]:
    """Serialize a GenerationStatus-like object for JSON error payloads."""
    return {
        "task_id": getattr(status, "task_id", None),
        "status": getattr(status, "status", None),
        "url": getattr(status, "url", None),
        "error": getattr(status, "error", None),
        "error_code": getattr(status, "error_code", None),
        "metadata": getattr(status, "metadata", None),
    }


#: Recovery line for a create whose outcome an idempotency probe could not
#: settle (#2220). Deliberately contradicts the retry advice the typed branches
#: would otherwise give: the write may already exist, so repeating it is the one
#: action that can make things worse.
_UNCONFIRMED_WRITE_NOTE = (
    "The outcome of this write is unknown: it may or may not have been created, "
    "and no further attempt was made once the check came back inconclusive. "
    "Check the notebook (or the notebook's source list) before retrying — "
    "retrying blind can create a duplicate."
)


def _unconfirmed_write_note(exc: BaseException | None) -> str:
    return _UNCONFIRMED_WRITE_NOTE if exc is None else unconfirmed_hint(exc)


def exception_json_fields(exc: BaseException | None) -> dict[str, Any]:
    """Return JSON extra fields other CLI errors merge from ``exc``.

    Projects the bounded ``operation_metadata`` payload (commit state,
    recovery action, known ids) and, when the write may already exist,
    ``unconfirmed`` plus inspect-vs-retry ``hint``. Empty when ``exc``
    carries no mutation evidence.
    """
    extra: dict[str, Any] = dict(operation_metadata_payload(exc))
    if getattr(exc, "unconfirmed", False):
        extra["unconfirmed"] = True
        extra["hint"] = _unconfirmed_write_note(exc)
    return extra


def _data_table_rejection_hint(error: NotebookLMError) -> str | None:
    """Offer the CSV workaround for the confirmed Studio rejection in #2571."""
    if (
        not isinstance(error, RPCError)
        or normalize_grpc_status(error.rpc_code) is not GrpcStatusCode.INVALID_ARGUMENT
    ):
        return None
    metadata = error.operation_metadata
    if (
        metadata is None
        or metadata.operation != "artifacts.generate"
        or metadata.commit_state is not CommitState.REJECTED
        or error.unconfirmed
    ):
        return None
    ctx = click.get_current_context(silent=True)
    if (
        ctx is not None
        and ctx.command.name == "data-table"
        and ctx.parent is not None
        and ctx.parent.command.name == "generate"
    ):
        return (
            "Check the notebook's Studio panel for Data Table. If it is unavailable, "
            "use 'notebooklm ask' on the source to request CSV text."
        )
    return None


def _retained_source_note(source_id: str, stage: str) -> str:
    """Recovery line naming the source row a partial upload left behind.

    ``stage`` is *where* the upload stopped, not proof that any bytes were sent
    — it advances to ``"upload_finalize"`` before the body request is issued —
    so the wording states only that the upload did not complete.
    """
    return (
        f"The upload did not complete ({stage}). "
        f"Source {source_id} was registered and is still there; "
        f"delete it before retrying: notebooklm source delete {source_id}"
    )


def _output_error(
    message: str,
    code: str,
    json_output: bool,
    exit_code: int,
    extra: dict[str, Any] | None = None,
    hint: str | None = None,
) -> NoReturn:
    """Output error message in text or JSON format and exit.

    Args:
        message: Human-readable error message
        code: Error code for JSON output (e.g., "RATE_LIMITED", "AUTH_ERROR")
        json_output: If True, output as JSON; otherwise as text
        exit_code: Exit code to use
        extra: Additional fields to include in JSON output
        hint: Additional hint to show in text mode

    Note:
        Also exported as the public alias :func:`output_error`. The leading
        underscore name pre-dates the public-CLI-boundary contract enforced by
        ``tests/_guardrails/test_cli_boundary.py``; sibling ``cli/*`` modules may
        import the private name directly (intra-package, level-1 relative
        import), but ``cli/services/*`` and any other layer that crosses up
        through ``..error_handler`` must use the public alias to stay on the
        public side of that contract.
    """
    if json_output:
        response: dict = {"error": True, "code": code, "message": message}
        if extra:
            response.update(extra)
        click.echo(json.dumps(response, indent=2, default=str, ensure_ascii=False))
    else:
        safe_echo(message, err=True)
        if hint:
            safe_echo(hint, err=True)
    raise SystemExit(exit_code)


#: Public alias for :func:`_output_error` — see the function docstring for the
#: rationale. ``cli/services/*`` and other layers that must cross the CLI
#: package boundary import this name to stay on the public side of the
#: boundary contract enforced by ``tests/_guardrails/test_cli_boundary.py``.
output_error = _output_error


def emit_cancelled_and_exit(
    resume_hint: str | None = None,
    *,
    json_output: bool = False,
    extra: dict[str, Any] | None = None,
) -> NoReturn:
    """Emit a Ctrl-C cancellation message with an optional resume hint and exit 130.

    Used by the long-running ``--wait`` paths so SIGINT during a poll
    surfaces a friendly resume hint instead of a Python traceback. The hint
    follows the canonical phrasing from the audit:

        Cancelled. Resume with: notebooklm artifact poll <task_id>

    For ``source wait`` the parallel hint is ``notebooklm source wait <id>``
    (no separate poll command exists for sources).

    Args:
        resume_hint: Free-form resume command string. When ``None`` the helper
            emits a plain ``Cancelled.`` line, matching the generic
            KeyboardInterrupt branch in ``handle_errors``.
        json_output: When True, emit a structured envelope on stdout
            (``{"error": true, "code": "CANCELLED", ...}``) so automation can
            still parse the cancellation. When False, write to stderr.
        extra: Optional dict merged into the JSON envelope (e.g. ``{"task_id":
            "abc"}``). Ignored in text mode — the resume hint already names
            the resource.

    Always raises ``SystemExit(130)`` (128 + signal 2 / SIGINT).
    """
    if json_output:
        response: dict[str, Any] = {
            "error": True,
            "code": "CANCELLED",
            "message": "Cancelled by user",
        }
        if resume_hint:
            response["resume_hint"] = resume_hint
        if extra:
            response.update(extra)
        click.echo(json.dumps(response, indent=2, default=str, ensure_ascii=False))
    else:
        if resume_hint:
            safe_echo(f"\nCancelled. Resume with: {resume_hint}", err=True)
        else:
            safe_echo("\nCancelled.", err=True)
    raise SystemExit(130)


@contextmanager
def handle_errors(verbose: bool = False, json_output: bool = False) -> Generator[None, None, None]:
    """Context manager for consistent CLI error handling.

    Catches library exceptions and converts them to user-friendly
    error messages with appropriate exit codes.

    Exit codes:
        1: User/application error (validation, auth, rate limit, etc.)
        2: System/unexpected error (bugs, unhandled exceptions)
        130: Keyboard interrupt (128 + signal 2)

    Args:
        verbose: If True, show additional debug info (method_id, etc.)
        json_output: If True, output errors as JSON

    Example:
        @click.command()
        def my_command():
            with handle_errors():
                # ... command logic ...
    """

    def emit(
        exc: BaseException | None,
        message: str,
        code: str,
        json_out: bool,
        exit_code: int,
        extra: dict[str, Any] | None = None,
        hint: str | None = None,
    ) -> NoReturn:
        """Emit through :func:`_output_error`, folding in partial-upload recovery context.

        A post-registration ``add_file()`` failure propagates as its real typed
        cause (``AuthError`` / ``NetworkError`` / ``ValidationError`` / …) with
        ``source_id`` / ``stage`` attributes attached rather than a wrapper type
        (see ``_source/_upload_decode.raise_partial_upload_failure``), so it
        always lands in whichever branch below already matches that type and
        keeps that branch's re-auth / retry / ``retry_after`` guidance. This only
        *adds* the retained-source recovery context when those attributes are
        present. It is added as structured fields in JSON mode and as an extra
        text line otherwise — never by rewriting the branch's own message,
        because several branches build their text from a literal rather than
        from ``str(e)`` and would silently drop it.
        """
        if getattr(exc, "unconfirmed", False):
            # An idempotency probe could not determine whether a create
            # committed (#2220), so a write may be live. The branches below
            # match on TYPE, and a probe re-raises its transport/auth failure
            # unchanged — so a marked RateLimitError lands in the rate-limit
            # branch and is told "Retry after Ns", a marked AuthError is told to
            # re-login and retry, a marked NetworkError is told to try again.
            # Each of those invites the duplicate this marker exists to prevent.
            #
            # Correcting it here rather than in the ladder is deliberate, and is
            # the same reasoning as the retained-source block above: ``emit`` is
            # the one funnel every branch passes through, and several branches
            # build their text from a literal rather than from ``str(e)``, so a
            # per-branch fix would be both duplicated and easy to miss on the
            # next branch added. The code is overridden (not merely annotated)
            # because a script keying on ``RATE_LIMITED`` would otherwise back
            # off and retry exactly as the message told it not to.
            code = "UNCONFIRMED_WRITE"
            # REPLACE the branch's message rather than appending to it. The
            # branches bake their advice into the text — the rate-limit branch
            # renders "Error: Rate limited. Retry after 30s." and also sets a
            # ``retry_after`` field — so appending a warning leaves the original
            # instruction standing, first, and in JSON leaves it as the only
            # machine-readable guidance (``_output_error`` serializes ``extra``
            # but NOT ``hint``). ``str(exc)`` carries the underlying detail
            # without the advice.
            detail = redact_operation_text(exc if exc is not None else message)
            message = f"Error: this write could not be confirmed ({detail})"
            if extra:
                # Same reason: a stale ``retry_after`` is an instruction.
                extra = {k: v for k, v in extra.items() if k != "retry_after"}
            if not json_out:
                # Text mode prints ``hint`` after ``message``; JSON carries the
                # same inspect-vs-retry guidance via :func:`exception_json_fields`.
                hint = _unconfirmed_write_note(exc)
        operation_payload = operation_metadata_payload(exc)
        json_fields = exception_json_fields(exc)
        if json_out:
            if json_fields:
                extra = {**(extra or {}), **json_fields}
        elif operation_payload:
            rendered_metadata = json.dumps(
                operation_payload,
                ensure_ascii=False,
                separators=(",", ":"),
            )
            message = f"{message}\nOperation metadata: {rendered_metadata}"
        source_id = operation_payload.get("source_id")
        stage = operation_payload.get("stage")
        if isinstance(source_id, str) and isinstance(stage, str):
            if json_out:
                extra = {**(extra or {}), "source_id": source_id, "stage": stage}
            else:
                message = f"{message}\n{_retained_source_note(source_id, stage)}"
        _output_error(message, code, json_out, exit_code, extra=extra, hint=hint)

    try:
        yield
    except KeyboardInterrupt:
        if json_output:
            emit(None, "Cancelled by user", "CANCELLED", True, 130)
        else:
            safe_echo("\nCancelled.", err=True)
            raise SystemExit(130) from None
    except RateLimitError as e:
        retry_msg = f" Retry after {e.retry_after}s." if e.retry_after else ""
        extra_data: dict[str, Any] = {}
        if e.retry_after:
            extra_data["retry_after"] = e.retry_after
        if verbose and e.method_id:
            extra_data["method_id"] = e.method_id
        emit(
            e,
            f"Error: Rate limited.{retry_msg}",
            "RATE_LIMITED",
            json_output,
            1,
            extra=extra_data,
        )
    except AuthError as e:
        emit(
            e,
            f"Authentication error: {e}",
            "AUTH_ERROR",
            json_output,
            1,
            hint="Run 'notebooklm login' to re-authenticate.",
        )
    except ValidationError as e:
        emit(e, f"Validation error: {e}", "VALIDATION_ERROR", json_output, 1)
    except ConfigurationError as e:
        emit(e, f"Configuration error: {e}", "CONFIG_ERROR", json_output, 1)
    except NetworkError as e:
        emit(
            e,
            f"Network error: {e}",
            "NETWORK_ERROR",
            json_output,
            1,
            hint="Check your internet connection and try again.",
        )
    except NotebookLimitError as e:
        emit(
            e,
            str(e),
            "NOTEBOOK_LIMIT",
            json_output,
            1,
            extra=e.to_error_response_extra(),
        )
    except ArtifactTimeoutError as e:
        extra_data = {
            "notebook_id": e.notebook_id,
            "task_id": e.task_id,
            "timeout_seconds": e.timeout_seconds,
            "last_status": e.last_status,
            "status_history": list(e.status_history),
            "status_transitions": [
                _generation_status_extra(status) for status in e.status_transitions
            ],
            "stalled_phase": e.stalled_phase,
        }
        emit(
            e,
            f"Artifact timeout: {e}",
            "ARTIFACT_TIMEOUT",
            json_output,
            1,
            extra=extra_data,
        )
    except NotFoundError as e:
        # The ``NotFoundError`` umbrella catches every concrete
        # ``*NotFoundError`` (notebook / source / artifact / note / mind map),
        # which all derive ``(NotFoundError, RPCError, <Domain>Error)``. Placed
        # AFTER the more-specific branches (none of which are ancestors of a
        # ``*NotFoundError`` — verified by the handler's exception MRO) and
        # BEFORE the generic ``NotebookLMError`` catch-all so a missing resource
        # emits the typed ``NOT_FOUND`` envelope (matching the per-command
        # ``source``/``artifact``/``note get`` convention) instead of the
        # generic ``NOTEBOOKLM_ERROR``. This makes the central handler faithful
        # to the v0.8.0 raise-sites (e.g. ``get()`` -> raise,
        # ``rename``/``update`` on a missing target).
        nf_extra = _not_found_extra(e)
        if verbose and isinstance(e, RPCError) and e.method_id:
            nf_extra["method_id"] = e.method_id
        # Near-miss "did you mean" candidates (issue #1787), read once and used for
        # both the JSON envelope and the text-mode hint.
        nf_candidates = list(getattr(e, "candidates", ()) or ())
        if nf_candidates:
            nf_extra["candidates"] = nf_candidates
        emit(
            e,
            f"Error: {e}",
            "NOT_FOUND",
            json_output,
            1,
            extra=nf_extra or None,
            hint=did_you_mean_hint(nf_candidates) if nf_candidates else None,
        )
    except NotebookLMError as e:
        extra_info: dict[str, Any] | None = None
        if verbose and isinstance(e, RPCError) and e.method_id:
            extra_info = {"method_id": e.method_id}
        hint = _data_table_rejection_hint(e)
        if hint and json_output:
            extra_info = {**(extra_info or {}), "hint": hint}
        emit(e, f"Error: {e}", "NOTEBOOKLM_ERROR", json_output, 1, extra=extra_info, hint=hint)
    except click.ClickException:
        # Let Click handle its own exceptions (--help, bad args, etc.)
        raise
    except Exception as e:
        # Emit only the exception's primary message (``args[0]``) to
        # the user. ``str(e)`` would walk Python's default representation,
        # which for some third-party exceptions includes repr of every arg
        # — surfacing whatever the raise site put in (potentially full
        # subprocess output, response bodies, etc.). Pinning to ``args[0]``
        # keeps the contract: raise sites are responsible for producing a
        # safe message; the handler does not re-render.
        # Third-party exceptions can put non-string
        # objects in ``args[0]`` (e.g. ``ValueError(42)``, ``SomeErr({"code":
        # 404})``). The f-string below would call ``str()`` implicitly anyway,
        # but the explicit cast makes the contract obvious and avoids surprises
        # if the f-string is ever replaced with a different formatter.
        primary = str(e.args[0]) if e.args else type(e).__name__
        # Route the full exception (with cause chain + traceback) to the
        # redacting DEBUG logger so ``-vv`` users can still diagnose.
        logger.debug("Unexpected CLI exception", exc_info=True)
        emit(
            e,
            f"Unexpected error: {primary}",
            "UNEXPECTED_ERROR",
            json_output,
            2,
            hint="This may be a bug. Please report at https://github.com/teng-lin/notebooklm-py/issues",
        )
