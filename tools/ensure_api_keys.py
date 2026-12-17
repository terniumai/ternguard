"""Fill blank local moderation-API keys in .env, so the API and its local clients share them.

Generates only ternguard's own local secrets (TERNGUARD_STATE_KEY, TERNGUARD_API_KEYS,
TERNGUARD_DIAGNOSTIC_API_KEYS, TERNGUARD_API_KEY), and only where both the environment and .env
leave them blank. Provider keys are never generated. Values are never printed. `make moderation-api`
runs this first; the server itself still refuses to start without its keys.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Mapping

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ternguard._dotenv import fill_blank_values, read_dotenv  # noqa: E402
from ternguard.api.local_keys import local_key_updates  # noqa: E402


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    args = parser.parse_args(argv)
    generated = local_key_updates(read_dotenv(args.env_file), os.environ if environ is None else environ)
    if generated:
        fill_blank_values(args.env_file, generated)
        print(f"Generated {', '.join(generated)} in {args.env_file} (values not shown).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
