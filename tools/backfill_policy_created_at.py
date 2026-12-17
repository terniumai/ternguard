"""Backfill ``metadata.created_at`` on policy manifests from Git history.

Usage
-----
    python tools/backfill_policy_created_at.py            # bundled policies, write
    python tools/backfill_policy_created_at.py --dry-run
    python tools/backfill_policy_created_at.py path/to/policies

A manifest's creation is the author date of the commit that introduced it,
following renames and moves back to the original add. A copy or a re-add
after deletion starts a new policy. Manifests that already have
``created_at`` are never touched. Git history is only read here, once; the
result is written into the manifest so shallow clones and installs never
need it.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

_ROOT = Path(__file__).resolve().parent.parent
_BUNDLED = _ROOT / "ternguard" / "policy_configs"
_LAYERS = ("layer1", "layer2", "layer3", "responder")
_METADATA_OPEN = re.compile(r'^(?P<indent>[ \t]*)"metadata":\s*\{', re.MULTILINE)


def git_created_at(path: Path) -> Optional[str]:
    """UTC ISO author date of the commit that created ``path``, or None if untracked."""
    path = path.resolve()
    result = subprocess.run(
        ["git", "log", "--follow", "--name-status", "--format=%x00%aI", "--", path.name],
        cwd=path.parent,
        # Windows can drop empty Git config values from the native environment
        # when a caller restores os.environ. Pass the complete mapping.
        env=os.environ,
        capture_output=True,
        text=True,
        check=True,
    )
    for entry in result.stdout.split("\x00")[1:]:
        lines = [line for line in entry.splitlines() if line.strip()]
        if len(lines) < 2:
            continue
        status = lines[1].split("\t", 1)[0]
        # --follow also walks copies and re-adds matched by similarity; only
        # renames/moves continue the same policy.
        if status[:1] in {"A", "C"}:
            created = datetime.fromisoformat(lines[0].replace("Z", "+00:00")).astimezone(timezone.utc)
            return created.isoformat(timespec="seconds")
    return None


def insert_created_at(text: str, created_at: str) -> str:
    """Add ``created_at`` as the first metadata key, keeping hand formatting."""
    match = _METADATA_OPEN.search(text)
    if not match:
        raise ValueError("manifest has no metadata object")
    after = text[match.end():]
    empty = re.match(r"\s*\}", after)
    indent = match.group("indent")
    field = f'"created_at": {json.dumps(created_at)}'
    if empty:
        insertion = f"\n{indent}  {field}\n{indent}"
        return text[: match.end()] + insertion + after[empty.end() - 1:]
    return text[: match.end()] + f"\n{indent}  {field}," + after


def backfill(roots: list[Path], *, dry_run: bool = False) -> list[str]:
    problems: list[str] = []
    for root in roots:
        for layer in _LAYERS:
            for manifest in sorted((root / layer).glob("*.json")):
                text = manifest.read_text(encoding="utf-8")
                data = json.loads(text)
                if (data.get("metadata") or {}).get("created_at"):
                    continue
                created_at = git_created_at(manifest)
                if not created_at:
                    problems.append(f"{manifest}: not in Git history (uncommitted or shallow clone)")
                    continue
                updated = insert_created_at(text, created_at)
                expected = {**data, "metadata": {"created_at": created_at, **data["metadata"]}}
                if json.loads(updated) != expected:
                    problems.append(f"{manifest}: could not insert created_at without other changes")
                    continue
                print(f"{created_at}  {manifest}")
                if not dry_run:
                    manifest.write_text(updated, encoding="utf-8")
    return problems


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("roots", nargs="*", type=Path, default=[_BUNDLED], help="policy roots (default: bundled)")
    parser.add_argument("--dry-run", action="store_true", help="print dates without writing")
    args = parser.parse_args(argv)
    problems = backfill(args.roots, dry_run=args.dry_run)
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
