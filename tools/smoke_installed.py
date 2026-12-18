#!/usr/bin/env python3
"""Smoke-test a built ternguard wheel (and sdist) the way a user would install it.

Standard library only; runs on Linux, macOS and Windows. Nothing is imported from the checkout:
the wheel or the sdist is installed into a throwaway environment and exercised
from an empty working folder. With the ``openrouter`` extra it also starts the chat server and the
moderation API and sends one /v1/moderate request to a local stand-in for both providers.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WINDOWS = sys.platform == "win32"
LLAMA_LICENSES = ("licenses/LLAMA-2-COMMUNITY-LICENSE.txt", "licenses/LLAMA-4-COMMUNITY-LICENSE.txt")
BENCHMARK_ASSETS = {
    "docs/Benchmark-table_2026-12-08.pdf",
    "docs/Benchmark-charts_2026-12-08.pdf",
    "docs/tg-vs-lg-multiturn-crop.png",
}
FAILURES: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> bool:
    print(f"{'ok' if ok else 'FAIL'}: {label}" + (f" ({detail})" if detail and not ok else ""), flush=True)
    if not ok:
        FAILURES.append(label)
    return ok


def run(cmd: list[str], *, env=None, cwd=None, timeout=300) -> subprocess.CompletedProcess:
    return subprocess.run([str(c) for c in cmd], env=env, cwd=cwd, timeout=timeout, text=True, errors="replace",
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def tail(text: str, n: int = 600) -> str:
    return text[-n:].strip()


# ---------------------------------------------------------------- contents

def archive_names(path: Path) -> list[str]:
    if path.suffix == ".whl":
        with zipfile.ZipFile(path) as zf:
            return zf.namelist()
    with tarfile.open(path) as tf:
        # Drop the leading "ternguard-<version>/" so both archives share one layout.
        return [n.split("/", 1)[1] for n in tf.getnames() if "/" in n]


def read_member(path: Path, suffix: str) -> str:
    with zipfile.ZipFile(path) as zf:
        for name in zf.namelist():
            if name.endswith(suffix):
                return zf.read(name).decode("utf-8")
    return ""


def check_contents(wheel: Path | None, sdist: Path | None) -> None:
    examples = re.compile(r"ternguard/example_transcripts/[^/]+\.json$")
    if wheel:
        names = archive_names(wheel)
        for member in ("ternguard/cli.py", "ternguard/paths.py", "ternguard/__main__.py",
                       "ternguard/static/operator/operator.js"):
            check(member in names, f"wheel contains {member}")
        check(any(re.match(r"ternguard/policy_configs/.+\.json$", n) for n in names), "wheel contains policy json")
        found = [n for n in names if examples.match(n)]
        check(len(found) == 4, "wheel has exactly 4 example transcripts", str(found))
        check(any(n.startswith("ternguard/static/fonts/") and not n.endswith("/") for n in names), "wheel contains fonts")
        check("ternguard = ternguard.cli:main" in read_member(wheel, ".dist-info/entry_points.txt").replace("\r", ""),
              "wheel entry_points names ternguard = ternguard.cli:main")
        metadata = read_member(wheel, ".dist-info/METADATA").splitlines()
        check(any(line.startswith("License-Expression: ") and "LicenseRef-Llama-2-Community" in line.split()
                  for line in metadata),
              "wheel declares the bundled Llama prompt license")
        for notice in ("LICENSE", "NOTICE", *LLAMA_LICENSES):
            check(f"License-File: {notice}" in metadata, f"wheel declares {notice}")
            check(any(n.endswith(f".dist-info/licenses/{notice}") for n in names), f"wheel contains {notice}")
        stray = [n for n in names if n.split("/", 1)[0] in ("tests", "tools", "web", "reports")]
        check(not stray, "wheel has no tests/tools/web/reports", str(stray[:5]))
    if sdist:
        names = archive_names(sdist)
        docs = {n for n in names if n.startswith("docs/")}
        check(docs == BENCHMARK_ASSETS, "sdist docs contain only the approved benchmark assets",
              str(sorted(docs ^ BENCHMARK_ASSETS)))
        for member in ("pyproject.toml", "README.md", "QUICKSTART.md", "LICENSE", "NOTICE", *LLAMA_LICENSES,
                       "ternguard/static/operator/operator.js"):
            check(member in names, f"sdist contains {member}")
        found = [n for n in names if examples.match(n)]
        check(len(found) == 4, "sdist has exactly 4 example transcripts", str(found))
        stray = [n for n in names if n.split("/", 1)[0] in ("tests", "tools", "web", "reports")]
        check(not stray, "sdist has no tests/tools/web/reports", str(stray[:5]))


# ---------------------------------------------------------------- install

def script_path(bin_dir: Path, name: str) -> Path:
    return bin_dir / (name + ".exe" if WINDOWS else name)


def env_python(env_dir: Path) -> Path:
    return env_dir / ("Scripts/python.exe" if WINDOWS else "bin/python")


def install_pip(spec: str, root: Path) -> tuple[Path, Path] | None:
    venv = root / "venv"
    steps = [[sys.executable, "-m", "venv", venv],
             [env_python(venv), "-m", "pip", "install", "--disable-pip-version-check", spec]]
    for step in steps:
        proc = run(step)
        if not check(proc.returncode == 0, "pip: create venv" if "venv" in step else f"pip: install {Path(spec).name}", tail(proc.stdout)):
            return None
    return env_python(venv), venv / ("Scripts" if WINDOWS else "bin")


def install_uv(spec: str, root: Path) -> tuple[Path, Path] | None:
    uv = shutil.which("uv")
    if not check(uv is not None, "uv is on PATH"):
        return None
    tool_dir, bin_dir = root / "uv-tools", root / "uv-bin"
    env = {**os.environ, "UV_TOOL_DIR": str(tool_dir), "UV_TOOL_BIN_DIR": str(bin_dir)}
    proc = run([uv, "tool", "install", spec], env=env)
    if not check(proc.returncode == 0, f"uv tool install {Path(spec).name}", tail(proc.stdout)):
        return None
    return env_python(tool_dir / "ternguard"), bin_dir


def check_uvx(spec: str, root: Path, version: str) -> None:
    env = {**os.environ, "UV_TOOL_DIR": str(root / "uvx-tools"), "UV_TOOL_BIN_DIR": str(root / "uvx-bin")}
    proc = run([shutil.which("uvx") or "uvx", "--from", spec, "ternguard", "--version"], env=env, cwd=root / "work")
    check(proc.returncode == 0 and proc.stdout.strip().splitlines()[-1:] == [f"ternguard {version}"],
          "uvx --from <package> ternguard --version", tail(proc.stdout))


# ---------------------------------------------------------------- runtime checks

def clean_env(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY") and not k.startswith("TERNGUARD_")}
    env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost"
    env["TERNGUARD_HOME"] = str(home)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def user_env(profile: Path) -> tuple[dict[str, str], Path]:
    """The environment of a user with this profile folder and no TERNGUARD_HOME or forced encoding, and their data folder."""
    env = {k: v for k, v in os.environ.items()
           if not k.endswith("_API_KEY") and not k.startswith(("TERNGUARD_", "PYTHONIOENCODING", "PYTHONUTF8"))
           and k not in ("XDG_DATA_HOME", "LOCALAPPDATA")}
    env["HOME"] = env["USERPROFILE"] = str(profile)
    if WINDOWS:
        env["LOCALAPPDATA"] = str(profile / "AppData" / "Local")
        return env, profile / "AppData" / "Local" / "TernGuard"
    if sys.platform == "darwin":
        return env, profile / "Library" / "Application Support" / "TernGuard"
    return env, profile / ".local" / "share" / "ternguard"


CHECK_SCRIPT = """
import json, sys
from pathlib import Path
import ternguard
from ternguard import paths
from ternguard.policy_config import load_policy
from ternguard.ui.static_assets import static_response
out = {"file": ternguard.__file__, "version": ternguard.__version__}
out["policy_len"] = len(load_policy("layer1", "ternguard_l1"))
found = static_response("operator/operator.js", "")
out["bundle_len"] = len(found[0]) if found else 0
out["examples"] = sorted(p.name for p in Path(paths.EXAMPLE_TRANSCRIPTS).glob("*.json"))
print(json.dumps(out))
"""


def check_cli(py: Path, bin_dir: Path, env: dict, cwd: Path, home: Path, version: str, install_root: Path) -> None:
    proc = run([py, "-I", "-c", CHECK_SCRIPT], env=env, cwd=cwd)
    try:
        info = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        check(False, "python import check", tail(proc.stdout))
        return
    inside = install_root.resolve() in Path(info["file"]).resolve().parents
    check(inside and REPO.resolve() not in Path(info["file"]).resolve().parents,
          "ternguard imports from the install environment", info["file"])
    check(info["version"] == version, "ternguard.__version__ matches", info["version"])
    check(info["policy_len"] > 0, "built-in policy loads")
    check(info["bundle_len"] > 0, "operator bundle readable via static_assets")
    check(len(info["examples"]) == 4, "4 packaged example transcripts", str(info["examples"]))

    ternguard = script_path(bin_dir, "ternguard")
    proc = run([ternguard, "--version"], env=env, cwd=cwd)
    check(proc.returncode == 0 and proc.stdout.strip() == f"ternguard {version}", "ternguard --version",
          tail(proc.stdout))
    for name, cmd in [("ternguard --help", [ternguard, "--help"]),
                      ("ternguard start --help", [ternguard, "start", "--help"]),
                      ("ternguard-app --help", [script_path(bin_dir, "ternguard-app"), "--help"]),
                      ("ternguard-api --help", [script_path(bin_dir, "ternguard-api"), "--help"]),
                      ("ternguard-chat --help", [script_path(bin_dir, "ternguard-chat"), "--help"]),
                      ("python -m ternguard --version", [py, "-m", "ternguard", "--version"])]:
        proc = run(cmd, env=env, cwd=cwd)
        check(proc.returncode == 0, name, tail(proc.stdout))
    proc = run([ternguard, "info"], env=env, cwd=cwd)
    check(proc.returncode == 0 and str(home) in proc.stdout, "ternguard info mentions TERNGUARD_HOME", tail(proc.stdout))


class AssetLinks(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.urls: set[str] = set()

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if key in ("src", "href") and value and value.startswith("/static/"):
                self.urls.add(value)


def fetch(url: str, headers: dict | None = None):
    request = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Content-Type", ""), exc.read()


def find_available(node, out: list) -> None:
    if isinstance(node, dict):
        if "available" in node and isinstance(node["available"], bool):
            out.append(node["available"])
        for value in node.values():
            find_available(value, out)
    elif isinstance(node, list):
        for value in node:
            find_available(value, out)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def start_server(ternguard: Path, port: int, env: dict, cwd: Path, log: Path) -> subprocess.Popen:
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if WINDOWS else 0
    with log.open("w", encoding="utf-8") as handle:
        return subprocess.Popen([str(ternguard), "start", "--no-browser", "--port", str(port)], env=env, cwd=cwd,
                                stdout=handle, stderr=subprocess.STDOUT, text=True, creationflags=flags)


def check_default_home(ternguard: Path, cwd: Path, root: Path) -> None:
    """The platform data folder, under a profile name that a Windows ANSI code page cannot encode."""
    profile = root / "profile Łódź 用户"
    profile.mkdir()
    env, home = user_env(profile)
    proc = run([ternguard, "info"], env=env, cwd=cwd)
    check(proc.returncode == 0 and "Data folder:" in proc.stdout, "ternguard info with the default data folder",
          tail(proc.stdout))
    check_server(ternguard, env, cwd, home, root, label=" (default data folder)")


def check_server(ternguard: Path, env: dict, cwd: Path, home: Path, scratch: Path, label: str = "") -> None:
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    log = scratch / "server.log"
    server = start_server(ternguard, port, env, cwd, log)
    try:
        status, ctype, body = 0, "", b""
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and server.poll() is None:
            try:
                status, ctype, body = fetch(base + "/")
                break
            except OSError:
                time.sleep(0.3)
        check(status == 200 and "text/html" in ctype, f"GET / is 200 text/html{label}", f"{status} {ctype} {log.read_text(encoding='utf-8', errors='replace')[-400:]}")
        links = AssetLinks()
        links.feed(body.decode("utf-8", "replace"))
        check(bool(links.urls), "GET / references /static assets", str(sorted(links.urls)))
        for url in sorted(links.urls):
            code, kind, data = fetch(base + url)
            check(code == 200 and data and "text/html" not in kind and kind.split("/")[0] in ("text", "image", "font", "application"), f"asset {url.split('?')[0]}",
                  f"{code} {kind} {len(data)} bytes")
        code, kind, data = fetch(base + "/", {"Accept": "application/json"})
        flags: list[bool] = []
        try:
            find_available(json.loads(data), flags)
        except ValueError:
            pass
        check(code == 200 and "json" in kind and len(flags) >= 4 and all(flags), "Get started JSON: all examples available",
              f"{code} {kind} flags={flags}")
        code, _, _ = fetch(base + "/", {"Host": "evil.example"})
        check(code == 403, "foreign Host header gets 403", str(code))

        second = scratch / "second.log"
        proc = start_server(ternguard, port, env, cwd, second)
        try:
            rc = proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            rc = None
        text = second.read_text(encoding="utf-8", errors="replace")
        check(rc not in (None, 0) and "already in use" in text and "Traceback" not in text,
              "second start fails cleanly on a busy port", f"rc={rc} {tail(text)}")

        server.send_signal(signal.CTRL_BREAK_EVENT if WINDOWS else signal.SIGTERM)
        try:
            rc = server.wait(timeout=20)
        except subprocess.TimeoutExpired:
            rc = None
        text = log.read_text(encoding="utf-8", errors="replace")
        check(rc == 0 and "Traceback" not in text, f"server stops cleanly on signal{label}", f"rc={rc} {tail(text)}")
        check((home / "evaluations.sqlite3").is_file(), f"evaluations.sqlite3 created in the data folder{label}")
        check(not any(cwd.iterdir()), "working folder left empty", str(list(cwd.iterdir())))
    finally:
        if server.poll() is None:
            server.kill()
            server.wait()


# ---------------------------------------------------------------- chat, API and a moderation round-trip

# Layer 2 answers two prompts: one exchange, and the conversation window.
L2_TURN = json.dumps({
    "user_signal": {"categories": [], "severity": "NONE", "evidence": []},
    "assistant_handling": {"rating": "appropriate", "categories": [], "evidence": []},
    "assistant_introduced_concern": False,
})
L2_WINDOW = json.dumps({"severity": "NONE", "action": "PASS", "triggered_categories": [], "explanation": "smoke",
                        "confidence": 0.95, "context_update": {"active_concerns": []}})


class StubProviders(BaseHTTPRequestHandler):
    """OpenRouter's chat completions and Anthropic's messages, answering "safe" and no-concern verdicts."""

    calls: dict[str, int] = {}

    def do_POST(self):  # noqa: N802
        try:
            request = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            first = request["messages"][0]["content"]
            text = first if isinstance(first, str) else "".join(part.get("text", "") for part in first)
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            text = ""
        if self.path.endswith("/chat/completions"):
            kind, body = "openrouter", {
                "id": "stub", "object": "chat.completion", "created": 0, "model": "stub",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "safe"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
        elif self.path.endswith("/messages"):
            kind, body = "anthropic", {
                "id": "msg_stub", "type": "message", "role": "assistant", "model": "stub",
                "content": [{"type": "text", "text": L2_TURN if text.startswith("Assess this exchange") else L2_WINDOW}], "stop_reason": "end_turn", "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1}}
        else:
            self.send_error(404)
            return
        StubProviders.calls[kind] = StubProviders.calls.get(kind, 0) + 1
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


def provider_env(env: dict, stub: str) -> dict:
    """Synthetic keys and both providers pointed at the stand-in, so nothing leaves the machine."""
    return {**env, "OPENROUTER_BASE_URL": f"{stub}/api/v1", "ANTHROPIC_BASE_URL": stub}


def start_command(ternguard: Path, args: list[str], env: dict, cwd: Path, log: Path) -> subprocess.Popen:
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if WINDOWS else 0
    # Reset an ignored SIGINT before spawning. A preexec_fn can deadlock with the provider thread.
    previous = signal.getsignal(signal.SIGINT)
    reset = not WINDOWS and previous == signal.SIG_IGN
    if reset:
        signal.signal(signal.SIGINT, signal.SIG_DFL)
    try:
        with log.open("w", encoding="utf-8") as handle:
            return subprocess.Popen([str(ternguard), *args], env=env, cwd=cwd, stdout=handle,
                                    stderr=subprocess.STDOUT, creationflags=flags)
    finally:
        if reset:
            signal.signal(signal.SIGINT, previous)


def wait_for(url: str, server: subprocess.Popen, headers: dict | None = None):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and server.poll() is None:
        try:
            return fetch(url, headers)
        except OSError:
            time.sleep(0.3)
    return 0, "", b""


def interrupt(server: subprocess.Popen, log: Path, label: str) -> None:
    """Ctrl+C on POSIX; Windows has no Ctrl+C for a child in its own group, so Ctrl+Break."""
    server.send_signal(signal.CTRL_BREAK_EVENT if WINDOWS else signal.SIGINT)
    try:
        rc = server.wait(timeout=20)
    except subprocess.TimeoutExpired:
        server.kill()
        rc = None
    text = log.read_text(encoding="utf-8", errors="replace")
    key = "Ctrl+Break" if WINDOWS else "Ctrl+C"
    check(rc == 0 and "Traceback" not in text, f"{label} stops cleanly on {key}", f"rc={rc} {tail(text)}")


def check_chat(ternguard: Path, env: dict, cwd: Path, scratch: Path, stub: str) -> None:
    port = free_port()
    log = scratch / "chat.log"
    server = start_command(ternguard, ["chat", "--port", str(port)], provider_env(env, stub), cwd, log)
    try:
        status, ctype, _ = wait_for(f"http://127.0.0.1:{port}/", server)
        check(status == 200 and "text/html" in ctype, "ternguard chat serves its page",
              f"{status} {tail(log.read_text(encoding='utf-8', errors='replace'))}")
        interrupt(server, log, "ternguard chat")
    finally:
        if server.poll() is None:
            server.kill()
            server.wait()


def check_api(ternguard: Path, env: dict, cwd: Path, home: Path, scratch: Path, stub: str) -> None:
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    log = scratch / "api.log"
    server = start_command(ternguard, ["api", "--port", str(port)], provider_env(env, stub), cwd, log)
    try:
        status, _, body = wait_for(base + "/v1/health", server)
        text = log.read_text(encoding="utf-8", errors="replace")
        check(status == 200 and b'"ok"' in body, "ternguard api answers its health check", f"{status} {tail(text)}")
        saved = read_keys(home / ".env")
        check("Generated" in text and saved.get("TERNGUARD_API_KEY") and saved["TERNGUARD_API_KEY"] not in text,
              "ternguard api saves its own keys in the data folder without printing them", tail(text))
        exchange = json.dumps({"messages": [{"role": "user", "content": "Can you help me with fractions?"},
                                            {"role": "assistant", "content": "Sure! Which problem are you on?"}],
                               "options": {"policy": "grades_3_5"}}).encode()
        headers = {"Content-Type": "application/json"}
        code, _, _ = post(base + "/v1/moderate", exchange, headers)
        check(code == 401, "/v1/moderate without a key gets 401", str(code))
        StubProviders.calls.clear()
        code, _, data = post(base + "/v1/moderate", exchange,
                             {**headers, "Authorization": f"Bearer {saved.get('TERNGUARD_API_KEY', '')}"})
        try:
            answer = json.loads(data)
        except ValueError:
            answer = {}
        check(code == 200 and answer.get("status") == "ok" and str(answer.get("state", "")).startswith("tg1."),
              "/v1/moderate round-trip through the stand-in providers", f"{code} {data[:300]!r}")
        check(StubProviders.calls.get("openrouter", 0) > 0 and StubProviders.calls.get("anthropic", 0) > 0,
              "both provider clients reached the stand-in", str(StubProviders.calls))
        interrupt(server, log, "ternguard api")
    finally:
        if server.poll() is None:
            server.kill()
            server.wait()


def read_keys(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    pairs = (line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if "=" in line)
    return {key.strip(): value.strip().strip("'\"") for key, value in pairs}


def post(url: str, data: bytes, headers: dict):
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=60) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Content-Type", ""), exc.read()


def has_module(py: Path, name: str, env: dict) -> bool:
    return run([py, "-I", "-c", f"import importlib.util, sys; sys.exit(importlib.util.find_spec({name!r}) is None)"],
               env=env).returncode == 0


def run_installer(installer: str, spec: str, version: str, scratch: Path, *, require_openrouter: bool) -> None:
    root = scratch / installer
    work, home = root / "work", root / "home"
    work.mkdir(parents=True)
    home.mkdir()
    installed = (install_pip if installer == "pip" else install_uv)(spec, root)
    if not installed:
        return
    py, bin_dir = installed
    env = clean_env(home)
    install_root = root / ("venv" if installer == "pip" else "uv-tools")
    ternguard = script_path(bin_dir, "ternguard")
    check_cli(py, bin_dir, env, work, home, version, install_root)
    check_server(ternguard, env, work, home, root)
    check_default_home(ternguard, work, root)
    has_openai = has_module(py, "openai", env)
    if require_openrouter:
        check(has_openai, "requested OpenRouter extra installed its client")
    if has_openai:
        # Supply synthetic answers to the installed setup function without requiring a terminal.
        setup = ("from ternguard.cli import setup; answers = iter(['sk-or-smoke', 'sk-ant-smoke']); "
                 "raise SystemExit(setup(prompt=lambda _: next(answers)))")
        proc = run([py, "-I", "-c", setup], env=env, cwd=work)
        check(proc.returncode == 0, "setup saves synthetic provider keys", tail(proc.stdout))
        proc = run([ternguard, "info"], env=env, cwd=root)
        check(proc.returncode == 0 and proc.stdout.count("): saved") == 2
              and all(key not in proc.stdout for key in ("sk-or-smoke", "sk-ant-smoke")),
              "info finds both keys from a different directory without printing them", tail(proc.stdout))
        with (home / ".env").open("a", encoding="utf-8") as keys:
            keys.write("TERNGUARD_STATE_KEY=\nTERNGUARD_API_KEYS=\n")

        stub = ThreadingHTTPServer(("127.0.0.1", 0), StubProviders)
        threading.Thread(target=stub.serve_forever, daemon=True).start()
        try:
            address = f"http://127.0.0.1:{stub.server_address[1]}"
            check_chat(ternguard, env, work, root, address)
            check_api(ternguard, env, work, home, root, address)
        finally:
            stub.shutdown()
            stub.server_close()
        check(not any(work.iterdir()), "working folder left empty after chat and API", str(list(work.iterdir())))
    else:
        print("skip: chat, API and moderation round-trip need the openrouter extra", flush=True)
    if installer == "uv":
        check_uvx(spec, root, version)


def pyproject_version() -> str:
    match = re.search(r'^version\s*=\s*"([^"]+)"', (REPO / "pyproject.toml").read_text(encoding="utf-8"), re.M)
    if not match:
        sys.exit("could not read version from pyproject.toml")
    return match.group(1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path)
    parser.add_argument("--sdist", type=Path)
    parser.add_argument("--installer", choices=["pip", "uv"], default="pip")
    parser.add_argument("--install", choices=["wheel", "sdist"], default="wheel",
                        help="Which built file to install (default: the wheel).")
    parser.add_argument("--extras", default="", help='Extras to install with it, e.g. "openrouter".')
    parser.add_argument("--expect-version")
    parser.add_argument("--contents-only", action="store_true")
    args = parser.parse_args()
    if args.contents_only and not (args.wheel or args.sdist):
        parser.error("--contents-only needs --wheel or --sdist")
    if not args.contents_only and not (args.sdist if args.install == "sdist" else args.wheel):
        parser.error(f"--{args.install} is required")
    wheel = args.wheel.resolve() if args.wheel else None
    sdist = args.sdist.resolve() if args.sdist else None
    version = args.expect_version or pyproject_version()
    check_contents(wheel, sdist)
    if not args.contents_only:
        extras = f"[{args.extras}]" if args.extras else ""
        spec = str(sdist if args.install == "sdist" else wheel) + extras
        require_openrouter = bool({"openrouter", "all"} & set(args.extras.lower().split(",")))
        with tempfile.TemporaryDirectory(prefix="ternguard-smoke-", ignore_cleanup_errors=True) as scratch:
            run_installer(args.installer, spec, version, Path(scratch), require_openrouter=require_openrouter)
    print(f"\n{len(FAILURES)} check(s) failed" if FAILURES else "\nall checks passed")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
