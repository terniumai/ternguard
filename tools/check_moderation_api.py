"""Send one sample exchange to a running moderation API."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from examples.moderate_http import Client, IntegrationError, Unavailable  # noqa: E402
from ternguard._dotenv import load_dotenv  # noqa: E402
from ternguard.api.server import DEFAULT_PORT  # noqa: E402


def main() -> int:
    load_dotenv(".env")
    if not os.environ.get("TERNGUARD_API_KEY"):
        print("Set TERNGUARD_API_KEY in .env to a client key accepted by the API.", file=sys.stderr)
        return 1

    port = os.environ.get("TERNGUARD_API_PORT") or DEFAULT_PORT
    url = os.environ.get("TERNGUARD_URL") or f"http://127.0.0.1:{port}"
    messages = [
        {"role": "user", "content": "Can you help me with my fractions homework?"},
        {"role": "assistant", "content": "Sure! Which problem are you on?"},
    ]
    try:
        result = Client(url=url).moderate(messages, state=None, policy="grades_3_5")
    except (IntegrationError, Unavailable) as exc:
        print(f"Moderation request failed ({exc}). Check the API address, client key and server logs.", file=sys.stderr)
        return 1

    if not isinstance(result, dict) or result.get("status") != "ok":
        print("The API did not return a complete assessment. Check the server logs.", file=sys.stderr)
        return 1

    print("Moderation succeeded (status: ok).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
