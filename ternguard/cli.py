"""The ``ternguard`` command: one entry point for the dashboard, live chat, moderation API and setup."""

from __future__ import annotations

import argparse
import getpass
import importlib.util
import os
import platform
import re
import sqlite3
import sys
from typing import Callable, Optional, Sequence

from . import paths

PROVIDER_KEYS = (
    ("OPENROUTER_API_KEY", "OpenRouter", "the message check (Layer 1)"),
    ("ANTHROPIC_API_KEY", "Anthropic", "conversation tracking and session review (Layers 2 and 3)"),
)

UNWRITABLE = re.compile(r"readonly|read-only|unable to open|disk I/O")


def version() -> str:
    from .ui.brand import package_version

    return package_version() or "unknown"


def _start(argv: list[str]) -> None:
    from .app import main

    main(argv, prog="ternguard start", open_browser=True)


def _chat(argv: list[str]) -> None:
    from .chat.app import main

    main(argv, prog="ternguard chat")


def _api(argv: list[str]) -> None:
    from ._dotenv import fill_blank_values, read_dotenv
    from .api.local_keys import local_key_updates
    from .api.server import main

    # Like `make moderation-api`: a local API gets its own keys; the server alone still refuses to start without them.
    if not {"-h", "--help"} & set(argv):
        env_file = paths.dotenv_file()
        # The server loads the completed file once, so blank lines never mask the new values.
        generated = local_key_updates(read_dotenv(env_file), os.environ)
        if generated:
            paths.ensure_data_home()
            fill_blank_values(env_file, generated)
            print(f"Generated {', '.join(generated)} in {os.path.abspath(env_file)} (values not shown).", flush=True)

    main(argv, prog="ternguard api")


# These take the server's own options, so they are dispatched before the top-level parser sees them.
SERVERS: dict[str, tuple[Callable[[list[str]], None], str]] = {
    "start": (_start, "Run the operator dashboard and open it in your browser."),
    "chat": (_chat, "Run the live chat server."),
    "api": (_api, "Run the /v1/moderate moderation API."),
}


def _in_environment(name: str) -> bool:
    return bool(os.environ.get(name, "").strip())


def _key_source(name: str, saved: dict[str, str]) -> str:
    if _in_environment(name):
        return "set in the environment" if saved.get(name) else "set in the environment only, not saved"
    if saved.get(name):
        return "saved"
    return "missing"


def _key_problem(value: str) -> str:
    """Why a pasted value cannot be a provider key; empty when it can."""
    if any(ch.isspace() or not ch.isprintable() for ch in value):
        return "it contains a space or a control character"
    if re.match(r"[A-Za-z_][A-Za-z0-9_]*=", value):
        return "it starts with a variable name"
    return ""


def info() -> int:
    from ._dotenv import read_dotenv

    env_file = paths.dotenv_file()
    saved = read_dotenv(env_file)
    checkout = paths.checkout_root()
    store = os.environ.get("TERNGUARD_EVALUATION_STORE") or paths.evaluation_store()
    print(f"ternguard {version()}")
    print(f"Python {platform.python_version()} ({sys.executable})")
    if paths.uses_data_home():
        print(f"Data folder: {paths.data_home()}")
    else:
        print(f"Source checkout: {checkout} (data is kept under the working folder)")
    print(f"Database: {os.path.abspath(store)}")
    print(f"Keys file: {os.path.abspath(env_file)}")
    note = paths.unused_checkout_store(store)
    if note:
        print(note)
    for name, provider, _purpose in PROVIDER_KEYS:
        print(f"{provider} key ({name}): {_key_source(name, saved)}")
    if importlib.util.find_spec("openai") is None:
        print('OpenRouter support is not installed. Reinstall with the extra: "ternguard[openrouter]".')
    return 0


def setup(prompt: Callable[[str], str] = getpass.getpass) -> int:
    """Ask for the provider keys once and save them in the keys file; the dashboard never handles keys."""
    from ._dotenv import fill_blank_values, read_dotenv

    paths.ensure_data_home()
    env_file = paths.dotenv_file()
    saved = read_dotenv(env_file)
    if os.name == "posix":
        print(f"Keys are saved in {os.path.abspath(env_file)}, readable only by you.")
    else:  # mode bits do not protect a file on Windows
        print(f"Keys are saved in {os.path.abspath(env_file)}. Keep it private: anyone who can read it can use them.")
    print("Typing is hidden. Press Enter to keep the current value.\n")
    updates: dict[str, str] = {}
    try:
        for name, provider, purpose in PROVIDER_KEYS:
            state = _key_source(name, saved)
            while True:
                value = prompt(f"{provider} API key for {purpose} [{state}]: ").strip()
                problem = _key_problem(value)
                if not problem:
                    break
                print(f"Not saved: {problem}. Paste only the key, or press Enter to skip.")
            if value:
                updates[name] = value
    except (EOFError, KeyboardInterrupt):
        print("\nSetup cancelled; nothing was saved.")
        return 1
    if updates:
        fill_blank_values(env_file, updates, replace=True)
        print(f"\nSaved {', '.join(updates)}.")
    else:
        print("\nNothing changed.")
    if os.name == "posix" and env_file.is_file():
        # A file created by hand or copied from .env.example may be readable by others.
        try:
            os.chmod(env_file, 0o600)
        except OSError as exc:
            print(f"Warning: could not make {os.path.abspath(env_file)} readable only by you: {exc.strerror or exc}")
    saved = read_dotenv(env_file)
    for name, provider, _purpose in PROVIDER_KEYS:
        print(f"{provider} key ({name}): {_key_source(name, saved)}")
    unsaved = [name for name, *_ in PROVIDER_KEYS if _in_environment(name) and not saved.get(name)]
    if unsaved:
        print(f"Note: {', '.join(unsaved)} is set only in this terminal's environment and is not saved. Other "
              "terminals will not see it: run setup again and type the key to save it.")
    overridden = [name for name, *_ in PROVIDER_KEYS if _in_environment(name) and saved.get(name)]
    differing = [name for name in overridden if os.environ[name].strip() != saved[name].strip()]
    if differing:
        print(f"Note: {', '.join(differing)} is set in this terminal's environment to a different value from the "
              "saved one. This terminal uses the environment value; other terminals use the saved one. To save "
              "the new value, run setup again and type it at the prompt.")
    matching = [name for name in overridden if name not in differing]
    if matching:
        print(f"Note: {', '.join(matching)} is also set in the environment, which takes precedence over the file.")
    if importlib.util.find_spec("openai") is None:
        print('OpenRouter support is not installed. Reinstall with the extra: "ternguard[openrouter]".')
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ternguard",
        description="ternguard: layered safety checks for conversations with AI assistants.",
        epilog="Run 'ternguard COMMAND --help' for a command's options.",
    )
    parser.add_argument("--version", action="version", version=f"ternguard {version()}")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    for name, (_run, help_text) in SERVERS.items():
        commands.add_parser(name, help=help_text, add_help=False)
    commands.add_parser("setup", help="Save your OpenRouter and Anthropic API keys.")
    commands.add_parser("info", help="Show the version, data folder and which keys are set.")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> None:
    from .core.serving import safe_console

    safe_console()
    arguments = list(sys.argv[1:] if argv is None else argv)
    try:
        _dispatch(arguments)
    except (PermissionError, FileExistsError, NotADirectoryError, IsADirectoryError, sqlite3.OperationalError) as exc:
        # Other database errors are bugs and keep their traceback.
        if isinstance(exc, sqlite3.OperationalError) and not UNWRITABLE.search(str(exc)):
            raise
        print(f"ERROR: ternguard cannot access its data ({exc}). Check that the data folder is writable"
              " and the keys file can be read and updated.", file=sys.stderr)
        sys.exit(1)


def _dispatch(arguments: list[str]) -> None:
    if arguments and arguments[0] in SERVERS:
        SERVERS[arguments[0]][0](arguments[1:])
        return
    parser = _parser()
    args = parser.parse_args(arguments)
    if args.command == "setup":
        sys.exit(setup())
    if args.command == "info":
        sys.exit(info())
    parser.print_help()


__all__ = ["PROVIDER_KEYS", "info", "main", "setup", "version"]
