"""Layer 3: post-session and cross-session analyzer.

Re-exports ``Layer3Analyzer`` (runs asynchronously after a session ends, or as
a scheduled batch over one user's sessions), the session-history helpers used
to bound how much history is sent per analysis, and the L3 policy loader.
Layer 3 never blocks or alters the active conversation — it produces
operator-facing review signals only.
"""

from .l3_analyzer import Layer3Analyzer
from .history import (
    DEFAULT_SESSION_HISTORY_LIMIT,
    SessionHistory,
    SessionHistoryProvider,
    limit_session_history,
)
from .sqlite_history import SqliteSessionHistoryProvider
from .policies import load_policy, load_policy_definition, list_policy_definitions, list_policies

__all__ = [
    "DEFAULT_SESSION_HISTORY_LIMIT",
    "Layer3Analyzer",
    "SessionHistory",
    "SessionHistoryProvider",
    "SqliteSessionHistoryProvider",
    "limit_session_history",
    "list_policies",
    "list_policy_definitions",
    "load_policy",
    "load_policy_definition",
]
