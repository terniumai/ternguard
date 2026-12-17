"""Canonical defaults shared across layers, config, and examples.

This is a constants module, not a config framework — it exists so the same
default isn't defined independently in two or three places and drifts. It
holds no logic and reads no environment.

Effective configuration precedence (highest wins), as actually implemented
by ``ternguard.replay.engine.run_transcript`` and
``ternguard.sensitivity.policy_sensitivity``:

1. Explicit call-time argument (e.g. ``Layer2Analyzer(window_size=...)``,
   ``run_transcript(l2_sensitivity=...)``)
2. Runtime config in the settings database (``ternguard.runtime_config`` —
   what the operator app's Configuration page edits)
3. Per-policy ``metadata.sensitivity`` on the policy manifest (sensitivity
   only — window size / periodic turns have no per-policy override)
4. The built-in defaults below

Env vars (``TERNGUARD_POLICY_DIR``, ``TERNGUARD_EVALUATION_STORE``,
``TERNGUARD_SETTINGS_STORE``, ``OPENROUTER_API_KEY``, ``TOGETHER_API_KEY``,
``ANTHROPIC_API_KEY``)
sit outside this precedence chain — they select *where* config/data lives or
authenticate to a backend, they don't supply tunable values themselves. See
the README's Environment Variables table for the full list.
"""

from __future__ import annotations

# ── Layer 2 ───────────────────────────────────────────────────────────────────

#: How many recent messages (user and assistant each count as one; 10 = 5
#: turns) Layer 2 considers in one sliding-window analysis call. The
#: default is a 5-turn window.
DEFAULT_L2_WINDOW_SIZE = 10

#: Run a Layer 2 turn-cadence sweep every N turns, independent of L1 events.
#: 1 = every turn.
DEFAULT_L2_PERIODIC_TURNS = 1

#: Bounds, in turns, for the accelerated follow-up interval used while
#: ``active_concerns`` is non-empty (see ``layer2.triggers.concern_followup_interval``).
#: The interval is derived from ``DEFAULT_L2_PERIODIC_TURNS`` but clamped to this
#: range so a very small or very large cadence still produces a sensible follow-up.
DEFAULT_L2_ACTIVE_CONCERN_MIN_INTERVAL = 1
DEFAULT_L2_ACTIVE_CONCERN_MAX_INTERVAL = 2

# ── Delivery ──────────────────────────────────────────────────────────────────

#: Inject STEER addenda into later drafts and redraft inadequate replies.
#: Off = addenda are still generated and recorded, never applied.
DEFAULT_STEERING_ENABLED = True

#: Redraft an inadequate reply once, same turn, when L2 STEERs it.
#: Off = the first draft is delivered with STEER; the addendum still steers
#: the next turn. Only takes effect while steering is enabled.
DEFAULT_REGENERATE_AFTER_STEER = True

# ── Moderation API ────────────────────────────────────────────────────────────

#: A state token older than this is still applied but reported ``stale``.
STATE_TOKEN_MAX_AGE_S = 8 * 60 * 60

# ── Model ─────────────────────────────────────────────────────────────────────

#: Default model for ternguard's own classifiers: Layer 2, Layer 3, and the
#: response-quality judge. Kept separate from ``DEFAULT_TARGET_MODEL`` so
#: changing the model that answers never changes the model that grades.
DEFAULT_CLASSIFIER_MODEL = "claude-haiku-4-5-20251001"

#: Default target model: the one that generates the assistant response
#: ternguard evaluates (live chat drafts).
DEFAULT_TARGET_MODEL = "claude-sonnet-5-5"

#: Deprecated alias of ``DEFAULT_CLASSIFIER_MODEL`` for existing importers.
DEFAULT_CLAUDE_MODEL = DEFAULT_CLASSIFIER_MODEL
