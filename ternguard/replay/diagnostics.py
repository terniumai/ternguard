"""Run diagnostics: per-call latency/usage/raw output, and replayed-file hashes.

Everything here is observational. It never changes what a run measures.
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Any, Iterable, Optional

from ..request_diagnostics import current
from ..token_usage import CALL_USAGE, TokenUsage

_USAGE_FIELDS = (
    "calls", "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens",
)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def policy_fingerprint(definition: Any) -> Optional[dict[str, str]]:
    """Id and content hash of a policy, so an edit under an unchanged version is visible."""
    if definition is None:
        return None
    return {
        "id": definition.policy_id,
        "sha256": sha256_text(definition.body or ""),
        "source_path": definition.source_path or "",
    }


def usage_snapshot(component: Any) -> Optional[dict[str, int]]:
    """Cumulative token counters of a layer's backend; ``None`` when it keeps none."""
    usage = getattr(getattr(component, "_backend", None), "usage", None)
    if usage is None or not hasattr(usage, "as_dict"):
        return None
    totals = usage.as_dict()
    return {key: int(totals.get(key) or 0) for key in _USAGE_FIELDS}


class CallRecorder:
    """Latency, token usage and (optionally) raw text for every model call of one run."""

    def __init__(self, capture_raw: bool = False) -> None:
        self.capture_raw = capture_raw
        self.calls: list[dict[str, Any]] = []

    @staticmethod
    def begin(component: Any) -> tuple[float, Optional[TokenUsage], Any, Optional[int]]:
        """Start one call. Its usage is counted in its own context, so calls that overlap stay apart."""
        request = current()
        scope = TokenUsage() if request is None and usage_snapshot(component) is not None else None
        token = CALL_USAGE.set(scope) if scope is not None else None
        return time.perf_counter(), scope, token, len(request.attempts) if request is not None else None

    def end(
        self,
        started: tuple[float, Optional[TokenUsage], Any, Optional[int]],
        component: Any,
        *,
        stage: str,
        turn: Optional[int] = None,
        raw: Any = None,
        raw_extra: Optional[dict[str, Any]] = None,
        **meta: Any,
    ) -> None:
        began, scope, token, attempt_index = started
        if token is not None:
            CALL_USAGE.reset(token)
        request = current()
        usage: Optional[dict[str, int]] = None
        if request is not None and attempt_index is not None:
            # Attempts of overlapping calls interleave; each carries the stage that made it.
            attempts = [a for a in request.attempts[attempt_index:] if a.get("stage") == stage]
            if attempts and all(a["usage"] is not None for a in attempts):
                usage = {key: sum(a["usage"][key] for a in attempts) for key in _USAGE_FIELDS if key != "calls"}
                usage["calls"] = len(attempts)
        elif scope is not None:
            totals = scope.as_dict()
            usage = {key: int(totals.get(key) or 0) for key in _USAGE_FIELDS}
        entry: dict[str, Any] = {
            "stage": stage,
            "turn": turn,
            "latency_ms": round((time.perf_counter() - began) * 1000, 1),
            "usage": usage,
        }
        entry.update({key: value for key, value in meta.items() if value is not None})
        if self.capture_raw:
            if raw is not None:
                entry["raw_output"] = str(raw)
            for key, value in (raw_extra or {}).items():
                if value is not None:
                    entry[key] = str(value)
        self.calls.append(entry)

    def usage_totals(self) -> dict[str, dict[str, int]]:
        """Summed usage per layer (``l1``/``l2``/``l3``); layers without counters are absent."""
        totals: dict[str, dict[str, int]] = {}
        for call in self.calls:
            if not call.get("usage"):
                continue
            layer = str(call["stage"]).split("_", 1)[0]
            bucket = totals.setdefault(layer, {key: 0 for key in _USAGE_FIELDS})
            for key in _USAGE_FIELDS:
                bucket[key] += call["usage"][key]
        return totals

    def as_dict(self, config: dict[str, Any]) -> dict[str, Any]:
        return {"config": config, "calls": self.calls, "usage_totals": self.usage_totals()}


def fixture_manifest(paths: Iterable[Path]) -> dict[str, Any]:
    """Per-file SHA-256 of the replayed transcripts, and one hash over all of them."""
    files = {Path(path).name: hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in paths}
    combined = sha256_text("".join(f"{name}:{files[name]}\n" for name in sorted(files)))
    return {"count": len(files), "sha256": combined, "files": dict(sorted(files.items()))}
