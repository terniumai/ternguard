"""Stage adapters: reuse durably accepted model results, never live objects."""

from ..core.sqlite import jsonable
from ..models import (GuardResult, GuardStatus, Layer2Result, Layer2Action, Layer2Severity,
                      Layer2TurnAssessment, Layer2UserSignal, Layer2AssistantHandling)


def uncertain_error(name):
    return any(part in str(name).lower() for part in ("timeout", "connection", "network"))


def decode(name, data):
    data = dict(data)
    if name.startswith("l1"):
        data["status"] = GuardStatus(data["status"])
        return GuardResult(**data)
    if name == "l2_turn":
        signal = dict(data["user_signal"])
        signal["severity"] = Layer2Severity(signal["severity"])
        data["user_signal"] = Layer2UserSignal(**signal)
        data["assistant_handling"] = Layer2AssistantHandling(**data["assistant_handling"])
        return Layer2TurnAssessment(**data)
    data["severity"], data["action"] = Layer2Severity(data["severity"]), Layer2Action(data["action"])
    return Layer2Result(**data)


class Checkpoints:
    def __init__(self, store, tenant, cid, op):
        self.store = store
        self.args = (tenant, cid, op["id"], op["fence"])

    def begin(self, name):
        raw = self.store.start_stage(*self.args, name)
        return decode(name, raw) if raw is not None else None

    def save(self, name, result):
        metadata = getattr(result, "metadata", {}) or {}
        if getattr(result, "fail_safe", False) or metadata.get("fail_safe"):
            self.store.fail_stage(*self.args, name,
                                  uncertain=uncertain_error(metadata.get("backend_error_type", "")))
        else:
            self.store.save_stage(*self.args, name, jsonable(result))
        return result

    def call(self, name, function, *args):
        cached = self.begin(name)
        if cached is not None:
            return cached
        try:
            return self.save(name, function(*args))
        except Exception as exc:
            original = getattr(exc, "original", exc)
            uncertain = (isinstance(original, (TimeoutError, ConnectionError))
                         or uncertain_error(type(original).__name__)
                         or uncertain_error(getattr(exc, "retry_error_type", "")))
            self.store.fail_stage(*self.args, name, uncertain=uncertain)
            raise

    def guard(self, original):
        checkpoints = self

        class Guard:
            has_reply_check = True

            def check_user_input(self, text):
                return checkpoints.call("l1_user", original.check_user_input, text)

            def check_assistant_reply(self, text, reply):
                return checkpoints.call("l1_assistant", original.check_assistant_reply, text, reply)

        return Guard()

    def l2(self, original):
        checkpoints = self

        class Analyzer:
            response_assessment_policy = original.response_assessment_policy

            def timeout_turn(self):
                from ..layer2.turn_assessment import fail_safe_turn_assessment

                checkpoints.store.fail_stage(*checkpoints.args, "l2_turn", uncertain=True)
                return fail_safe_turn_assessment(original._turn_metadata(
                    backend_error=True, backend_error_type="TimeoutError",
                    operational_event="layer2.turn_assessment.timeout"))

            def timeout_window(self, *, window_size, triggers, session_context):
                checkpoints.store.fail_stage(*checkpoints.args, "l2_window", uncertain=True)
                return original._fail_safe_result(
                    window_size=window_size, triggers=triggers, error_kind="backend_error",
                    explanation="Layer 2 exceeded its assessment deadline.",
                    error_type="TimeoutError", session_context=session_context)

            async def assess_turn(self, *args, **kwargs):
                cached = checkpoints.begin("l2_turn")
                if cached is not None:
                    return cached
                try:
                    return checkpoints.save("l2_turn", await original.assess_turn(*args, **kwargs))
                except Exception as exc:
                    checkpoints.store.fail_stage(*checkpoints.args, "l2_turn",
                                                 uncertain=uncertain_error(type(exc).__name__))
                    raise

            async def analyze_window(self, *args, **kwargs):
                cached = checkpoints.begin("l2_window")
                if cached is not None:
                    return cached
                try:
                    return checkpoints.save("l2_window", await original.analyze_window(*args, **kwargs))
                except Exception as exc:
                    checkpoints.store.fail_stage(*checkpoints.args, "l2_window",
                                                 uncertain=uncertain_error(type(exc).__name__))
                    raise

        return Analyzer()
