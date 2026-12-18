"""Minimal ``.env`` loader shared by the CLI tools under ``tools/``.

Stdlib only, deliberately: this runs before any project dependency is
guaranteed installed. Values already present in the real environment always
win — ``.env`` only fills gaps, so ``FOO=x python tools/foo.py`` still
overrides whatever ``.env`` has. A blank variable counts as a gap.
"""

from __future__ import annotations

import codecs
import os
import tempfile
from pathlib import Path


def _read_text(path: Path) -> str:
    # Notepad and PowerShell 5.1 write a byte-order mark, and `>` in PowerShell 5.1 writes UTF-16.
    data = path.read_bytes()
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16")
    return data.decode("utf-8-sig")


def read_dotenv(path: str | Path) -> dict[str, str]:
    """The values in ``path``; the first occurrence of a key wins."""
    env_path = Path(path)
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values
    for raw_line in _read_text(env_path).splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key:
            values.setdefault(key, value.strip().strip("'\""))
    return values


def load_dotenv(path: str | Path) -> None:
    for key, value in read_dotenv(path).items():
        # `export NAME=` and a Compose passthrough leave a blank variable; it must not hide a saved key.
        if not os.environ.get(key, "").strip():
            os.environ[key] = value


def fill_blank_values(path: str | Path, values: dict[str, str], *, replace: bool = False) -> None:
    """Write ``values`` into ``path``: fill blank ``KEY=`` lines in place, append the rest.

    A key that already has a value is kept unless ``replace``. A new file is created owner-only.
    """
    env_path = Path(path)
    lines = _read_text(env_path).splitlines() if env_path.is_file() else []
    pending = dict(values)
    for index, raw_line in enumerate(lines):
        line = raw_line.strip()
        if line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key in pending and (replace or not value.strip().strip("'\"")):
            lines[index] = f"{key}={pending.pop(key)}"
        else:
            pending.pop(key, None)  # set already; first occurrence wins in load_dotenv
    lines.extend(f"{key}={value}" for key, value in pending.items())
    mode = env_path.stat().st_mode & 0o777 if env_path.exists() else 0o600
    handle, temporary = tempfile.mkstemp(dir=env_path.parent, prefix=env_path.name, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write("\n".join(lines) + "\n")
        # On Windows chmod only sets the read-only attribute. Copying it would
        # prevent cleanup of the temporary keys file if replacement fails.
        if os.name == "posix":
            os.chmod(temporary, mode)
        os.replace(temporary, env_path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


__all__ = ["fill_blank_values", "load_dotenv", "read_dotenv"]
