"""Keep the developer's real ``.env`` out of the suite.

Several tools load the repository ``.env`` at import time; discovery imports
them, which would leak local keys and settings into every later test.
"""
from pathlib import Path

from ternguard import _dotenv

_REPO_ENV = Path(__file__).resolve().parents[1] / ".env"
_load_dotenv = _dotenv.load_dotenv


def _load_dotenv_except_repo(path):
    if Path(path).resolve() != _REPO_ENV:
        _load_dotenv(path)


_dotenv.load_dotenv = _load_dotenv_except_repo
