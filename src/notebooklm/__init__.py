"""NotebookLM Automation - RPC-based automation for Google NotebookLM.

Example usage:
    from notebooklm import NotebookLMClient

    async with NotebookLMClient.from_storage() as client:
        notebooks = await client.notebooks.list()
        await client.sources.add_url(notebook_id, "https://example.com")
        result = await client.chat.ask(notebook_id, "What is this about?")

Note:
    This library uses undocumented Google APIs that can change without notice.
    See docs/troubleshooting.md for guidance on handling API changes.
"""

# Runtime Python version guard (must run before any PEP 604 syntax is evaluated)
from ._version_check import check_python_version as _check_python_version  # noqa: E402

_check_python_version()
del _check_python_version

# Configure logging (must run before other imports that create loggers)
from ._logging import (
    configure_logging,
    correlation_id,
    get_request_id,
    reset_request_id,
    set_request_id,
)

configure_logging()

# Version sourced from pyproject.toml via importlib.metadata
import logging
from importlib.metadata import PackageNotFoundError, version

_logger = logging.getLogger(__name__)

try:
    __version__ = version("notebooklm-py")
except PackageNotFoundError:
    __version__ = "0.0.0.dev0"  # Fallback when package is not installed
    _logger.debug(
        "Package 'notebooklm-py' not found in metadata. "
        "Using fallback version '%s'. This is normal during development.",
        __version__,
    )

# Public API: Android Live Voice
from ._live import LiveSession

# Public API: Types and dataclasses
from ._types.immersive import ImmersivePreview, ImmersiveShow

# Public API: Authentication
from .auth import AuthTokens

# Public API: Client
from .client import NotebookLMClient

# Public API: Exceptions (centralized in exceptions.py)
from .exceptions import (
    AmbiguousResearchTaskError,  # Domain: Research
    # Domain: Artifacts
    ArtifactDownloadError,
    ArtifactError,
    ArtifactFeatureUnavailableError,
    ArtifactInProgressTimeoutError,
    ArtifactNotFoundError,
    ArtifactNotReadyError,
    ArtifactParseError,
    ArtifactPendingTimeoutError,
    ArtifactTimeoutError,
    # RPC Protocol
    AuthError,
    AuthExtractionError,
    # Domain: Chat
    ChatError,
    ChatResponseParseError,
    ClientError,
    # Domain: Collections
    CollectionError,
    CollectionNotFoundError,
    # Validation/Config
    ConfigurationError,
    DecodingError,
    # Domain: Source labels
    LabelError,
    LabelNotFoundError,
    MindMapError,
    MindMapNotFoundError,
    MissingDependencyError,
    # Network
    NetworkError,
    # Idempotency
    NonIdempotentRetryError,
    # Domain: Notebooks
    NotebookError,
    NotebookLimitError,
    # Base
    NotebookLMError,
    NotebookNotFoundError,
    NoteError,
    NoteNotFoundError,
    # Cross-domain umbrellas
    NotFoundError,
    OperationTimeoutError,
    # Domain: Sources
    PlayBookNotExportableError,
    RateLimitError,
    ResearchError,
    ResearchStartUnavailableError,
    ResearchTaskMismatchError,
    ResearchTimeoutError,
    RPCError,
    RPCResponseTooLargeError,
    RPCTimeoutError,
    ServerError,
    SourceAddError,
    SourceError,
    SourceNotFoundError,
    SourceProcessingError,
    SourceTimeoutError,
    UnknownRPCMethodError,
    UnsupportedOperationError,
    ValidationError,
    # Cross-domain umbrellas (wait/poll timeouts)
    WaitTimeoutError,
)
from .live import (
    LiveAudio,
    LiveBufferOverflowError,
    LiveEstablished,
    LiveEvent,
    LiveGoAway,
    LiveInterrupted,
    LiveSessionClosedError,
    LiveTranscript,
    LiveTurnComplete,
)
from .types import (
    AccountLimits,
    Artifact,
    ArtifactCreationCapability,
    ArtifactCustomizationChoices,
    ArtifactInfographic,
    ArtifactListing,
    ArtifactListingComponent,
    ArtifactListingFailure,
    ArtifactLookup,
    ArtifactLookupStatus,
    ArtifactMedia,
    ArtifactMediaType,
    ArtifactSlide,
    ArtifactType,
    ArtifactUserState,
    AskResult,
    AudioArtifactUserState,
    AudioFormat,
    AudioLength,
    BlockKind,
    BlockStyle,
    ChatGoal,
    ChatHistoryTurn,
    ChatMode,
    ChatReference,
    ChatResponseLength,
    ChatSession,
    ChatSessionStatus,
    ChatTurnStatus,
    CitedSourceSelection,
    ClientMetricsSnapshot,
    Collection,
    ComicLength,
    ComicStyle,
    ConnectionLimits,
    ConversationTurn,
    ConversationTurnKey,
    CopiedArtifact,
    CopiedSource,
    CustomizationChoice,
    DiscoveryMode,
    DocumentAnnotation,
    DocumentBlock,
    DriveMimeType,
    DriveSourceStatus,
    EmptyAnswerReason,
    ExpertIntelligenceSourceMetadata,
    ExportType,
    FlashcardArtifactUserState,
    GenerationState,
    GenerationStatus,
    InfographicDetail,
    InfographicOrientation,
    InfographicStyle,
    Label,
    ListInfo,
    ListStyle,
    MagicArtifactType,
    MindMap,
    MindMapKind,
    MindMapResult,
    NextStepSuggestion,
    Note,
    Notebook,
    NotebookDescription,
    NotebookMetadata,
    PlayBook,
    PlayBookExportReason,
    PremiumFeatureInfo,
    PromptSuggestion,
    QuizDifficulty,
    QuizQuantity,
    QuizQuestionType,
    RelevantChunk,
    ReportFormat,
    ReportPreset,
    ReportSuggestion,
    ResearchSource,
    ResearchStart,
    ResearchStatus,
    ResearchTask,
    ResearchTerminationReason,
    RpcTelemetryEvent,
    ShareAccess,
    SharedUser,
    SharePermission,
    ShareStatus,
    ShareViewLevel,
    SlideDeckFormat,
    SlideDeckLength,
    Source,
    SourceDeleteOutcome,
    SourceFulltext,
    SourceGuide,
    SourceStatus,
    SourceSummary,
    SourceType,
    StructuredDocument,
    # Enums for configuration
    SuggestedTopic,
    TableCell,
    TextSpan,
    ToolsetPreference,
    UnknownArtifactUserState,
    # Warnings
    UnknownTypeWarning,
    UsageAction,
    UsageActionCostTier,
    UsageActionKind,
    UsageSummary,
    UsageSummaryStatus,
    UsageWindow,
    UsageWindowKind,
    UserSettings,
    VideoFormat,
    VideoStyle,
    utf16_len,
)

# Public API: Utility helpers
from .utils import resolve_chat_reference_passage

__all__ = [
    "SourceDeleteOutcome",
    "ArtifactCreationCapability",
    "__version__",
    # Client (main entry point)
    "NotebookLMClient",
    # Android Live Voice
    "LiveSession",
    "LiveAudio",
    "LiveBufferOverflowError",
    "LiveEstablished",
    "LiveEvent",
    "LiveGoAway",
    "LiveInterrupted",
    "LiveSessionClosedError",
    "LiveTranscript",
    "LiveTurnComplete",
    # Auth
    "AuthTokens",
    # Observability
    "correlation_id",
    "get_request_id",
    "set_request_id",
    "reset_request_id",
    # Types
    "AccountLimits",
    "UserSettings",
    "UsageSummary",
    "UsageWindow",
    "UsageAction",
    "ConnectionLimits",
    "ClientMetricsSnapshot",
    "RpcTelemetryEvent",
    "Notebook",
    "PremiumFeatureInfo",
    "ChatSession",
    "ToolsetPreference",
    "ChatSessionStatus",
    "NotebookDescription",
    "NotebookMetadata",
    "SuggestedTopic",
    "Source",
    "SourceFulltext",
    "RelevantChunk",
    "SourceGuide",
    "SourceSummary",
    "Artifact",
    "ArtifactListing",
    "ArtifactListingComponent",
    "ArtifactListingFailure",
    "ArtifactLookup",
    "ArtifactLookupStatus",
    "ArtifactInfographic",
    "ArtifactMedia",
    "ArtifactMediaType",
    "ArtifactSlide",
    "ArtifactUserState",
    "AudioArtifactUserState",
    "FlashcardArtifactUserState",
    "UnknownArtifactUserState",
    "GenerationState",
    "GenerationStatus",
    "ReportPreset",
    "ReportSuggestion",
    "MindMap",
    "MindMapKind",
    "MindMapResult",
    "Note",
    "Label",
    "Collection",
    "ChatHistoryTurn",
    "ChatTurnStatus",
    "EmptyAnswerReason",
    "ConversationTurn",
    "ConversationTurnKey",
    "ArtifactCustomizationChoices",
    "CopiedArtifact",
    "CopiedSource",
    "PlayBook",
    "PlayBookExportReason",
    "ExpertIntelligenceSourceMetadata",
    "CustomizationChoice",
    "NextStepSuggestion",
    "ChatReference",
    "AskResult",
    "ChatMode",
    "PromptSuggestion",
    "CitedSourceSelection",
    "ResearchStatus",
    "ResearchSource",
    "ResearchTask",
    "ResearchStart",
    "ResearchTerminationReason",
    "SharedUser",
    "ShareStatus",
    # Utility helpers
    "resolve_chat_reference_passage",
    # Base Exceptions
    "NotebookLMError",
    "ValidationError",
    "ConfigurationError",
    "UnsupportedOperationError",
    "MissingDependencyError",
    # Cross-domain umbrellas
    "NotFoundError",
    # RPC/Network Exceptions
    "RPCError",
    "DecodingError",
    "UnknownRPCMethodError",
    "AuthError",
    "AuthExtractionError",
    "NetworkError",
    "RPCTimeoutError",
    "RPCResponseTooLargeError",
    "RateLimitError",
    "ServerError",
    "ClientError",
    # Idempotency
    "NonIdempotentRetryError",
    # Domain Exceptions: Notebooks
    "NotebookError",
    "NotebookNotFoundError",
    "NotebookLimitError",
    # Domain Exceptions: Chat
    "ChatError",
    "ChatResponseParseError",
    # Domain Exceptions: Sources
    "SourceError",
    "PlayBookNotExportableError",
    "SourceAddError",
    "SourceProcessingError",
    "SourceTimeoutError",
    "SourceNotFoundError",
    # Domain Exceptions: Artifacts
    "ArtifactError",
    "ArtifactFeatureUnavailableError",
    "ArtifactNotFoundError",
    "ArtifactNotReadyError",
    "ArtifactParseError",
    "ArtifactDownloadError",
    "ArtifactTimeoutError",
    "ArtifactPendingTimeoutError",
    "ArtifactInProgressTimeoutError",
    # Domain Exceptions: Research
    "AmbiguousResearchTaskError",
    "ResearchError",
    "ResearchStartUnavailableError",
    "ResearchTimeoutError",
    "ResearchTaskMismatchError",
    # Domain Exceptions: Notes
    "NoteError",
    "NoteNotFoundError",
    # Domain Exceptions: Mind maps
    "MindMapError",
    "MindMapNotFoundError",
    # Domain Exceptions: Source labels
    "LabelError",
    "LabelNotFoundError",
    # Domain Exceptions: Collections
    "CollectionError",
    "CollectionNotFoundError",
    # Cross-domain umbrella: wait/poll timeouts
    "WaitTimeoutError",
    "OperationTimeoutError",
    # Warnings
    "UnknownTypeWarning",
    # User-facing type enums (str enums for .kind property)
    "SourceType",
    "ArtifactType",
    "UsageSummaryStatus",
    "UsageWindowKind",
    "UsageActionKind",
    "UsageActionCostTier",
    # Configuration enums
    "AudioFormat",
    "ComicLength",
    "ComicStyle",
    "ImmersiveShow",
    "ImmersivePreview",
    "AudioLength",
    "VideoFormat",
    "VideoStyle",
    "QuizQuantity",
    "QuizDifficulty",
    "QuizQuestionType",
    "InfographicOrientation",
    "InfographicDetail",
    "InfographicStyle",
    "SlideDeckFormat",
    "SlideDeckLength",
    "ReportFormat",
    "ChatGoal",
    "ChatResponseLength",
    "MagicArtifactType",
    "DriveMimeType",
    "ExportType",
    "SourceStatus",
    "DriveSourceStatus",
    "DiscoveryMode",
    "ShareAccess",
    "ShareViewLevel",
    "SharePermission",
    "BlockKind",
    "BlockStyle",
    "DocumentAnnotation",
    "DocumentBlock",
    "ListInfo",
    "ListStyle",
    "StructuredDocument",
    "TableCell",
    "TextSpan",
    "utf16_len",
]
