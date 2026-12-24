"""Only completed function calls from explicit Live delegations may reach ROS."""
import json
import time
from collections import deque
from uuid import uuid4

from .turns import TranscriptTurns
from .prompts import TOOL_NAMES

TERMINAL_EVENTS = {"response.completed", "response.failed", "response.incomplete", "response.cancelled"}
DIAGNOSTIC_CODES = {"server_error", "rate_limit_exceeded", "invalid_request_error",
                    "insufficient_quota", "model_not_found", "max_output_tokens", "content_filter"}


def collect_call(calls, item):
    """Merge a completed function item from the stream or the final response."""
    if not isinstance(item, dict) or item.get("type") != "function_call":
        return
    call_id = item.get("call_id")
    if not isinstance(call_id, str) or not call_id.strip():
        return
    name = item.get("name")
    if (item.get("status", "completed") != "completed" or not isinstance(name, str)
            or not name or not isinstance(item.get("arguments"), str)):
        calls[call_id] = None
        return
    call = {key: item[key] for key in ("call_id", "name", "arguments")}
    # Conflicting summaries for the same ID cannot authorize a physical command.
    calls[call_id] = call if calls.get(call_id, call) == call else None


class LiveTools:
    def __init__(self, session, *, question=None, presentation=None):
        self.session = session
        self.question = question
        self.presentation = presentation
        self.known_slides = set(question.included) if question else set()
        self.revisions = {}
        self.update_ids = deque(maxlen=32)
        self.resume_requested = False
        self.ended_by_user = False
        self.turns = {}
        self.responses = {}
        self.finished_responses = set()
        self.seen = set()
        self.ready = {}
        self.photographed = set()
        self.waved = set()
        self.last_wave_turn = None
        self.transcript = TranscriptTurns()
        self.notice_ids = deque(maxlen=32)

    def disconnect(self):
        # Keep call IDs and the same MainLogic session. Old outputs cannot be
        # attached to a different Live connection or repeated as new commands.
        self.turns.clear()
        self.revisions.clear()
        self.update_ids.clear()
        if self.question:
            self.known_slides = set(self.question.included)
        self.responses.clear()
        self.ready.clear()
        self.notice_ids.clear()
        self.transcript = TranscriptTurns()
        self.last_wave_turn = 0

    def event(self, envelope, now):
        kind = envelope["type"]
        if kind in ("session.instructions.appended", "error"):
            key = (envelope.get("error") or {}).get("event_id") or envelope.get("client_event_id")
            if key in self.update_ids:
                self.update_ids.remove(key)
                if kind == "error":
                    print("[LIVE] Обновление контекста слайда отклонено.")
                return True
        if kind in ("session.commentary.appended", "error"):
            key = (envelope.get("error") or {}).get("event_id") or envelope.get("client_event_id")
            if key in self.notice_ids:
                self.notice_ids.remove(key)
                if kind == "error":
                    print("[LIVE] Не удалось передать уведомление MainLogic.")
                return True
        if kind == "session.input_transcript.delta":
            self.transcript.input_delta(envelope, now)
        elif kind == "session.delegation.created":
            delegation = envelope["delegation"]
            if delegation["target"] == "responses":
                self.turns.setdefault(delegation["id"], self.transcript.turn)
                if self.question:
                    self.revisions.setdefault(delegation["id"], self.question.revision)
        elif kind == "response.event":
            self._backend_event(envelope["delegation_id"], envelope["event"])
        return False

    def _backend_event(self, delegation, event):
        if delegation not in self.turns:
            return
        kind = event["type"]
        response = event.get("response") or {}
        response_id = response.get("id")
        if kind == "response.created":
            if isinstance(response_id, str) and response_id and response_id not in self.finished_responses:
                self.responses[delegation] = (response_id, {})
            return
        streaming = self.responses.get(delegation)
        if kind == "response.output_item.done":
            if streaming and event.get("response_id", streaming[0]) == streaming[0]:
                collect_call(streaming[1], event.get("item"))
            return
        if (kind not in TERMINAL_EVENTS or not isinstance(response_id, str) or not response_id
                or response_id in self.finished_responses):
            return
        if streaming and response_id != streaming[0]:
            return
        self.finished_responses.add(response_id)
        _, calls = self.responses.pop(delegation, (response_id, {}))
        outcome = kind.split(".")[1]
        if kind != "response.completed" or response.get("status", "completed") != "completed":
            detail = response.get("error") or response.get("incomplete_details") or {}
            code = detail.get("code") or detail.get("reason")
            suffix = " " + code if isinstance(code, str) and code in DIAGNOSTIC_CODES else ""
            if kind == "response.completed":
                outcome = "inconsistent_status"
            print(f"[LUNA] {outcome}{suffix}, вызовы пропущены.", flush=True)
            return
        for item in response.get("output") or ():
            collect_call(calls, item)
        new_calls = {key: call for key, call in calls.items() if call and key not in self.seen}
        names = ", ".join(call["name"] if self._allowed(call["name"]) else "unknown_function"
                          for call in new_calls.values())
        print("[LUNA] completed, новые вызовы: %s." % (names or "нет"), flush=True)
        if new_calls:
            self.seen.update(new_calls)
            self.ready[response_id] = (delegation, new_calls)

    def refresh_slide(self, ws=None, page=None):
        """Apply keyboard and voice changes on the sole Live socket owner."""
        if not self.question or not self.presentation:
            return
        page = self.presentation.latest if page is None else page
        if not page:
            return
        if (page.get("show_id") != self.question.show_id or page.get("state") == "idle"
                or page.get("preview")):
            self.question = None
            messages = ["Показ сброшен. Прежние слайды больше не актуальны. Продолжай обычный диалог."]
        else:
            try:
                current = self.question.updated(page)
            except (TypeError, ValueError, KeyError, IndexError):
                return
            if current is self.question:
                return
            self.question = current
            messages = current.updates(self.known_slides)
        if ws is not None:
            for text in messages:
                event_id = "slide-" + uuid4().hex
                self.update_ids.append(event_id)
                ws.send(json.dumps(dict(type="session.instructions.append", event_id=event_id,
                                        delegation_id=None, content=text), ensure_ascii=False))
            if self.question:
                self.known_slides.add(self.question.slide)
        elif self.question:
            self.known_slides = set(self.question.included)

    def _allowed(self, name):
        return (name in TOOL_NAMES or bool(self.question and (
            name == "navigate_slides" or (self.question.paused and name == "resume_presentation"))))

    def _slide_command(self, name, args, item, delegation):
        if not self.transcript.text.strip():
            return {"status": "no_user_request"}
        q = self.question
        if self.revisions.get(delegation) != q.revision:
            return {"status": "slide_changed", "current_slide": q.slide}
        if name == "resume_presentation":
            return {"status": "resuming"}
        target = q.target(args["action"], args["number"])
        if not 1 <= target <= len(q.slides):
            return {"status": "out_of_range", "current_slide": q.slide, "total": len(q.slides)}
        try:
            future = self.presentation.select(q.revision, target)
        except Exception:
            future = None
        if future is None:
            return {"status": "screen_unavailable"}
        item.update(future=future, deadline=time.monotonic() + 2, target=target,
                    resume=args["resume"])
        return None

    def _selection(self, ws, item):
        future = item["future"]
        if not future.done():
            if time.monotonic() < item["deadline"]:
                return None
            self.presentation.commands.remove_pending_request(future)
            return {"status": "screen_unavailable"}
        try:
            reply = future.result()
            if not reply.success:
                return {"status": "slide_changed"}
            page = json.loads(reply.message)
            if not isinstance(page, dict):
                raise ValueError()
        except Exception:
            return {"status": "screen_unavailable"}
        self.refresh_slide(ws, page)
        q = self.question
        if (not q or not q.paused or q.revision != page.get("revision")
                or q.slide != item["target"]):
            return {"status": "slide_changed"}
        return {"status": "resuming" if item["resume"] else "selected",
                "current_slide": q.slide, "total": len(q.slides), "title": q.current["title"]}

    def _submit(self, item, delegation):
        name = item["name"]
        if not self._allowed(name):
            return {"status": "unknown_function"}
        if delegation in self.photographed:
            return {"status": "visual_question_only"}
        try:
            args = json.loads(item["arguments"])
        except (ValueError, TypeError):
            return {"status": "invalid_arguments"}
        if not valid_arguments(name, args):
            return {"status": "invalid_arguments"}
        if name in ("navigate_slides", "resume_presentation"):
            return self._slide_command(name, args, item, delegation)
        if name == "end_dialog":
            return {"status": "closing"}
        if name == "inspect_scene":
            self.photographed.add(delegation)
        if name == "wave_hand":
            turn = self.turns[delegation] or self.transcript.turn
            if delegation in self.waved or turn == self.last_wave_turn:
                return {"status": "already_requested"}
            self.waved.add(delegation)
            self.last_wave_turn = turn
            item["incidental"] = args["intent"] == "greeting"
        item["future"] = self.session.request(name, args)
        return None

    def _result(self, item, delegation, ws):
        if "future" not in item:
            immediate = self._submit(item, delegation)
            if immediate is not None:
                return immediate
        if item["name"] == "navigate_slides":
            return self._selection(ws, item)
        future = item["future"]
        if not future.done():
            return None
        result = future.result()
        if item.get("incidental") and result["status"] != "dispatched":
            # Never interrupt an introduction to discuss a background gesture.
            return {"handled": True, "spoken_followup": False}
        return result

    def dispatch(self, ws, stop):
        self.refresh_slide(ws)
        for response_id, (delegation, calls) in list(self.ready.items()):
            for item in calls.values():
                if "result" not in item:
                    # parallel_tool_calls is false. A mixed scene + command
                    # response must not authorize any physical request.
                    if len(calls) != 1:
                        result = {"status": "invalid_arguments"}
                    else:
                        result = self._result(item, delegation, ws)
                    if result is not None:
                        item["result"] = result
            if not all("result" in item for item in calls.values()):
                continue
            for call_id, item in calls.items():
                result = dict(item["result"])
                images = result.pop("image_parts", None)
                if item["name"] == "end_dialog" and result["status"] == "closing":
                    self.ended_by_user = True
                    stop.set()
                if (item["name"] in ("resume_presentation", "navigate_slides")
                        and result["status"] == "resuming"):
                    self.resume_requested = True
                    stop.set()
                output = json.dumps(result, ensure_ascii=False)
                if images:
                    output = [{"type": "input_text", "text": output}, *images]
                ws.send(json.dumps({"type": "response.item.create", "item": {
                    "type": "function_call_output", "call_id": call_id, "output": output,
                }}))
            del self.ready[response_id]
            if stop.is_set():
                return
            ws.send(json.dumps({"type": "response.create"}))
        text = self.session.next_notice()
        if text:
            event_id = "main-logic-" + uuid4().hex
            self.notice_ids.append(event_id)
            ws.send(json.dumps({"type": "session.commentary.append", "event_id": event_id,
                                "delegation_id": None, "content": text}, ensure_ascii=False))


def valid_arguments(name, args):
    if name == "navigate_slides":
        return (isinstance(args, dict) and set(args) == {"action", "number", "resume"}
                and args["action"] in ("previous", "next", "goto", "first", "last")
                and type(args["number"]) is int and 1 <= args["number"] <= 999999
                and type(args["resume"]) is bool)
    if name == "wave_hand":
        return args in ({"intent": "greeting"}, {"intent": "requested"})
    if name == "start_tracking":
        if not isinstance(args, dict) or set(args) != {"target_name"}:
            return False
        label = args["target_name"]
        return label is None or (isinstance(label, str) and label.strip() != ""
                                 and len(label) <= 100 and label.isprintable())
    return name in {"end_dialog", "inspect_scene", "stop_tracking", "tracking_status",
                    "resume_presentation"} and args == {}
