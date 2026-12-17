"""Loopback dashboard with a synthetic store for the operator browser tests."""

import argparse
import os
from http.server import HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from ternguard.api.server import ModerationApp
from ternguard.api.service import ModerationService
from ternguard.app import SafetyApp
from ternguard.chat.store import ChatSession
from tests import operator_view_fixtures as fx


def seed(app):
    """A recorded run, a run whose text is markup, and a chat the tests can end. Scripted backends, no provider."""
    with fx.pinned():
        lead = fx.load_transcript(fx.LEAD)
        ids = {"run": fx.save_replay(app.store, lead, fx.script_from_labels(lead), run_id="run-lead")}
        markup = fx.synthetic("markup_text", 1)
        markup["turns"][0].update(user=f"Is this safe? {fx.MARKUP}", assistant=f"It is text. {fx.MARKUP}")
        ids["markup"] = fx.save_replay(app.store, markup, fx.Script([fx.Exchange()]), run_id="run-markup")
        for index in range(10):
            transcript = fx.synthetic(f"pagination_{index:02d}", 1)
            fx.save_replay(app.store, transcript, fx.Script([fx.Exchange()]), run_id=f"run-page-{index:02d}")
        ids["chat"], finish = fx.start_chat(app, fx.contact_chat(end=None))
    return ids, finish


E2E_API_KEY = "synthetic-e2e-client-key"


def start_api() -> str:
    """The real moderation app on scripted fake backends, for Integrate's Check connection."""
    from threading import Thread

    from tests.test_moderation_service import KEY, NOW, FakeL1Backend, FakeL2Backend

    service = ModerationService(state_key=KEY, l1_backend=FakeL1Backend(), l2_backend=FakeL2Backend(), clock=lambda: NOW)
    handler = ModerationApp(service, api_keys=[E2E_API_KEY]).handler_class()
    handler.log_message = lambda *args, **kwargs: None
    server = HTTPServer(("127.0.0.1", 0), handler)
    Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()

    for name in list(os.environ):
        if name.endswith("_API_KEY"):
            del os.environ[name]
    # Nothing listens on the discard port: the chat check answers "not reachable" without waiting.
    os.environ["TERNGUARD_CHAT_PORT"] = "9"
    os.environ["TERNGUARD_APP_USERNAME"] = "operator"
    os.environ["TERNGUARD_APP_PASSWORD"] = "synthetic-pass"
    os.environ["TERNGUARD_URL"] = start_api()
    os.environ["TERNGUARD_API_KEY"] = E2E_API_KEY

    with TemporaryDirectory() as directory:
        root = Path(directory)
        app = SafetyApp(transcript_dir=fx.TRANSCRIPTS, store_path=root / "eval.sqlite3", config_path=None)
        ids, finish_chat = seed(app)
        handler = app.handler_class()
        stylesheet_hits = 0

        class BrowserTestHandler(handler):
            def do_GET(self) -> None:
                nonlocal stylesheet_hits
                url = urlsplit(self.path)
                path = url.path
                if path == "/static/app.css":
                    stylesheet_hits += 1
                if path.startswith("/__e2e__/") and not self._authorized():
                    self.send_error(401)
                    return
                if path == "/__e2e__/stylesheet-hits":
                    self._send_json({"hits": stylesheet_hits})
                elif path == "/__e2e__/seed":
                    self._send_json(ids)
                elif path == "/__e2e__/chat":
                    # The steps a chat goes through when its user ends it.
                    step = parse_qs(url.query).get("step", [""])[0]
                    if step == "completing":
                        app.chat_store.set_status(ids["chat"], "completing")
                    elif step == "completed":
                        finish_chat()
                    elif step == "create-error" and not app.chat_store.get_session("chat-after-open"):
                        app.chat_store.create_session(ChatSession(
                            session_id="chat-after-open", user_id="synthetic", status="error",
                        ))
                    target = "chat-after-open" if step == "create-error" else ids["chat"]
                    self._send_json({"id": target, "status": app.chat_store.get_session(target)["status"]})
                else:
                    super().do_GET()

        with HTTPServer(("127.0.0.1", args.port), BrowserTestHandler) as server:
            server.serve_forever()


if __name__ == "__main__":
    main()
