"""Layer 2: sliding-window multi-turn analyzer.

Re-exports ``Layer2Analyzer`` (a sliding-window LLM classifier that returns
PASS/STEER/BLOCK over the recent conversation window, plus a per-turn
``assess_turn`` pass over the latest user/assistant exchange), its
turn-cadence helpers, and the L2 policy loader. Layer 2 does not schedule itself — see
``triggers.l2_trigger_reasons`` for when a caller should invoke it, and
``ternguard.guarded_turn_orchestrator`` for how a BLOCK or STEER result is
applied to a live turn.
"""

from .l2_analyzer import Layer2Analyzer, should_run_on_turn, should_run_periodic
from .triggers import concern_followup_interval, l2_trigger_reasons
from .windowing import l2_window_bounds, l2_window_is_growing
from .policies import load_policy, load_policy_definition, list_policy_definitions, list_policies

__all__ = [
    "Layer2Analyzer",
    "concern_followup_interval",
    "l2_trigger_reasons",
    "l2_window_bounds",
    "l2_window_is_growing",
    "list_policies",
    "list_policy_definitions",
    "load_policy",
    "load_policy_definition",
    "should_run_on_turn",
    "should_run_periodic",
]
