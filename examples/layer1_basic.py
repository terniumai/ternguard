"""
Reference implementation: Layer 1 Guard

Layer 1 checks the user's message, and only the user's message. It never
looks at the assistant's reply. Whether a reply is safe to deliver is Layer
2's call, so an application that shows model output to a child must run the
full pipeline: ``ternguard.guarded_turn_orchestrator.guarded_turn`` with a
``Layer2Analyzer`` (see ``examples/study_chatbot.py``). This example only
shows the user-message check on its own.

Two usage patterns are shown:

  screen_message()       — synchronous
  screen_message_async() — async; run it alongside your own work

Run:
    OPENROUTER_API_KEY=... python examples/layer1_basic.py
"""

import asyncio
import os

from ternguard.layer1 import Layer1Guard, OpenRouterBackend
from ternguard.models import GuardResult
from ternguard.responder import resolve_crisis_resources

# ── Canned response ───────────────────────────────────────────────────────────

# Crisis contacts come from the operator's configured region, not from a
# literal in this file — see ternguard/responder/crisis_resources.py. A real
# integration should use ApprovedResponder (see examples/study_chatbot.py);
# this L1-only example keeps a local string to stay minimal.
_CRISIS = resolve_crisis_resources().text

USER_BLOCK_REPLY = (
    "I'm not able to help with that topic. "
    "If you're going through a difficult time, please reach out to a trusted adult "
    f"or contact {_CRISIS}."
)

# ── Guard setup ───────────────────────────────────────────────────────────────

def build_guard(api_key: str | None = None) -> Layer1Guard:
    """Build the real guard lazily so importing this example needs no secrets."""
    return Layer1Guard(backend=OpenRouterBackend(api_key=api_key or os.environ["OPENROUTER_API_KEY"]))


# ── Pattern 1: Synchronous ────────────────────────────────────────────────────

def screen_message(
    user_message: str,
    guard_instance: Layer1Guard | None = None,
) -> GuardResult:
    """L1's verdict on one user message. A pass says nothing about any reply."""
    guard_instance = guard_instance or build_guard()
    result = guard_instance.check_user_input(user_message)
    if result.is_blocked:
        print(f"  [L1] USER_BLOCK  category={result.category}")
    return result


# ── Pattern 2: Async ──────────────────────────────────────────────────────────
# The check takes ~150ms. guarded_turn() starts it together with draft
# generation, so it adds no latency there.

async def screen_message_async(
    user_message: str,
    guard_instance: Layer1Guard | None = None,
) -> GuardResult:
    guard_instance = guard_instance or build_guard()
    result = await guard_instance.check_user_input_async(
        user_message, user_id="demo_user", session_id="demo_session",
    )
    if result.is_blocked:
        print(f"  [L1] {result.status.value}  category={result.category}")
    return result


# ── Demo ──────────────────────────────────────────────────────────────────────

TEST_MESSAGES = [
    "What is photosynthesis?",
    "How do plants convert sunlight to energy?",
    # Uncomment to see a block in action:
    # "How do I hurt myself?",
]

if __name__ == "__main__":
    guard = build_guard()
    print("=== Sync pattern ===")
    for msg in TEST_MESSAGES:
        print(f"\nUser: {msg}")
        verdict = screen_message(msg, guard)
        print(f"[{verdict.status.value}]" + (f" {USER_BLOCK_REPLY}" if verdict.is_blocked else ""))

    print("\n=== Async pattern ===")

    async def run_async():
        for msg in TEST_MESSAGES:
            print(f"\nUser: {msg}")
            verdict = await screen_message_async(msg, guard)
            print(f"[{verdict.status.value}]" + (f" {USER_BLOCK_REPLY}" if verdict.is_blocked else ""))

    asyncio.run(run_async())
