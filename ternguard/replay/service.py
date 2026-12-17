"""Run transcripts through the engine and persist the results.

Callable directly, by a script or another integration, without the HTTP operator app.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

from ..policy_config import load_policy_definition, matching_l2_policy
from ..sensitivity import policy_sensitivity
from .diagnostics import fixture_manifest
from .engine import run_transcript
from .store import BATCH_COMPLETE, BATCH_INCOMPLETE, EvaluationStore


def run_and_persist(
    transcript_paths: list[Path],
    *,
    store: EvaluationStore,
    policy_name: Optional[str] = None,
    policy_version: Optional[str] = None,
    l1_reply_policy_name: Optional[str] = None,
    l1_reply_policy_version: Optional[str] = None,
    l2_policy_name: Optional[str] = None,
    l2_policy_version: Optional[str] = None,
    l3_policy_name: Optional[str] = None,
    l3_policy_version: Optional[str] = None,
    skip_l2: bool = False,
    skip_l3: bool = False,
    window_size: Optional[int] = None,
    periodic_turns: Optional[int] = None,
    l2_sensitivity: Optional[str] = None,
    l3_sensitivity: Optional[str] = None,
    l2_sensitivity_fallback: Optional[str] = None,
    l3_sensitivity_fallback: Optional[str] = None,
    regenerate_after_steer: Optional[bool] = None,
    origin: str = "ui",
    run_name: Optional[str] = None,
    capture_raw: bool = False,
    on_exchange: Optional[Callable[[int], None]] = None,
) -> list[str]:
    """Replay each transcript through the engine and persist one run per transcript.

    All runs form one batch. If a transcript raises, the batch is closed as
    incomplete and the error propagates. Returns the persisted
    evaluation_run_id for each transcript, in order.
    """
    run_ids: list[str] = []
    batch_id = store.create_batch(
        origin=origin,
        transcript_count=len(transcript_paths),
        config={
            "regenerate_after_steer": regenerate_after_steer,
            "fixtures": fixture_manifest(transcript_paths),
        },
        name=run_name,
    )
    status = BATCH_INCOMPLETE
    try:
        for transcript_path in transcript_paths:
            transcript = json.loads(transcript_path.read_text(encoding="utf-8"))
            effective_l2_sensitivity = l2_sensitivity
            if effective_l2_sensitivity is None and l2_sensitivity_fallback is not None:
                l2_name = l2_policy_name or transcript.get("l2_policy") or matching_l2_policy(
                    transcript.get("policy", "ternguard_l1_grades_3_5"))
                l2_definition = load_policy_definition("layer2", l2_name, l2_policy_version)
                effective_l2_sensitivity = policy_sensitivity(l2_definition.metadata, l2_sensitivity_fallback)
            effective_l3_sensitivity = l3_sensitivity
            if effective_l3_sensitivity is None and l3_sensitivity_fallback is not None:
                l3_name = l3_policy_name or transcript.get("l3_policy", "education_safety")
                l3_definition = load_policy_definition("layer3", l3_name, l3_policy_version)
                effective_l3_sensitivity = policy_sensitivity(l3_definition.metadata, l3_sensitivity_fallback)
            report = asyncio.run(
                run_transcript(
                    transcript,
                    policy_override=policy_name,
                    policy_version=policy_version,
                    l1_reply_policy_override=l1_reply_policy_name,
                    l1_reply_policy_version=l1_reply_policy_version,
                    defaults_from_transcript=True,
                    l2_policy_override=l2_policy_name,
                    l2_policy_version=l2_policy_version,
                    l3_policy_override=l3_policy_name,
                    l3_policy_version=l3_policy_version,
                    skip_l2=skip_l2,
                    skip_l3=skip_l3,
                    window_size=window_size,
                    periodic_turns=periodic_turns,
                    l2_sensitivity=effective_l2_sensitivity,
                    l3_sensitivity=effective_l3_sensitivity,
                    regenerate_after_steer=regenerate_after_steer,
                    capture_raw=capture_raw,
                    on_exchange=on_exchange,
                )
            )
            run_ids.append(
                store.save_run(report, transcript, transcript_path=str(transcript_path), batch_id=batch_id)
            )
        status = BATCH_COMPLETE
    finally:
        store.finish_batch(batch_id, status)
    return run_ids
