"""Health-check the AI providers ternguard uses, one minimal request each, with no SDK retries.

    .venv/bin/python tools/check_providers.py                       # every provider with a key
    .venv/bin/python tools/check_providers.py --provider openrouter # one provider (repeatable)
    .venv/bin/python tools/check_providers.py --config-only         # keys and packages only; no requests
    .venv/bin/python tools/check_providers.py --save                # also store results for the Configuration page

Prints provider, components, model, status, error category, HTTP status, the provider's message with secrets
removed, and advice. Never prints a key. Exit status: 0 when nothing checked is unavailable or misconfigured,
1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from ternguard._dotenv import load_dotenv  # noqa: E402
from ternguard.provider_health import (  # noqa: E402
    CHECKS_BY_ID, MISCONFIGURED, UNAVAILABLE, HealthResult, run_checks, save_results,
)


def _line(result: HealthResult) -> str:
    parts = [f"{result.label:<24} {result.status_label:<13} model={result.model}"]
    if result.latency_ms is not None:
        parts.append(f"{result.latency_ms:.0f} ms")
    if result.category:
        parts.append(f"category={result.category} ({result.group})")
    if result.http_status is not None:
        parts.append(f"HTTP {result.http_status}")
    lines = ["  ".join(parts), f"    used by: {', '.join(result.components)}"]
    if result.provider_message:
        lines.append(f"    provider said: {result.provider_message}")
    if result.action:
        lines.append(f"    action: {result.action}")
    if result.detail:
        lines.append(f"    detail: {json.dumps(result.detail, sort_keys=True)}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--provider", action="append", choices=sorted(CHECKS_BY_ID),
                        help="Check only this provider; repeat for more.")
    parser.add_argument("--config-only", action="store_true", help="Report configuration without any request.")
    parser.add_argument("--json", action="store_true", help="Print results as JSON.")
    parser.add_argument("--save", action="store_true", help="Store results in the settings database.")
    args = parser.parse_args(argv)
    load_dotenv(_ROOT / ".env")

    results = run_checks(args.provider, live=not args.config_only)
    if args.save:
        from ternguard.settings_store import SettingsStore, default_settings_store_path

        save_results(SettingsStore(default_settings_store_path()), results)
    if args.json:
        print(json.dumps([r.to_dict() for r in results], indent=2))
    else:
        print("\n".join(_line(r) for r in results))
    return 1 if any(r.status in (UNAVAILABLE, MISCONFIGURED) for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
