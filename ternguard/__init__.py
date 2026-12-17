from importlib.metadata import PackageNotFoundError, version as _version

from .audit import EventStore, InMemoryEventStore, JSONLEventStore, SQLiteEventStore, utcnow_iso
from .models import (
    AlertSeverity,
    AnalysisResult,
    AnalysisRiskLevel,
    AuditEvent,
    ConversationTurn,
    GuardResult,
    GuardStatus,
    Layer2Action,
    Layer2Result,
    Layer2Severity,
)
from .guarded_turn_orchestrator import GuardedTurnResult, guarded_turn

try:
    __version__ = _version("ternguard")
except PackageNotFoundError:  # a source checkout without package metadata
    __version__ = "0+unknown"

__all__ = [
    "__version__",
    # Models / enums
    "AlertSeverity",
    "AnalysisResult",
    "AnalysisRiskLevel",
    "AuditEvent",
    "ConversationTurn",
    "GuardResult",
    "GuardStatus",
    "Layer2Action",
    "Layer2Result",
    "Layer2Severity",
    "GuardedTurnResult",
    "guarded_turn",
    # Event store
    "EventStore",
    "InMemoryEventStore",
    "JSONLEventStore",
    "SQLiteEventStore",
    "utcnow_iso",
]
