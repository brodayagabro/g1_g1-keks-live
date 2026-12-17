"""Delegation, validity and replay checks with no ROS or hardware dependencies."""
import json
from concurrent.futures import Future
from threading import Event
from unittest.mock import Mock

import pytest

from g1_voice_dialog.prompts import LIVE_PROMPT, delegation_config
from g1_voice_dialog.tools import LiveTools


class Exchange:
    def __init__(self):
        self.ws = Mock()
        self.port = Mock()
        self.port.next_notice.return_value = None
        self.port.request.return_value = Future()
        self.tools = LiveTools(self.port)
        self.stop = Event()

    def call(self, name, args, uid="1", *, begin=True, finish="completed", delegation=None):
        delegation = delegation or "d" + uid
        if begin:
            self.tools.event({"type": "session.delegation.created",
                              "delegation": {"id": delegation, "target": "responses"}}, 1)
        item = {"type": "function_call", "name": name, "arguments": json.dumps(args),
                "call_id": "c" + uid, "status": "completed"}
        result = {"id": "r" + uid, "status": finish, "output": [item]}
        for event in ({"type": "response.created", "response": {"id": "r" + uid}},
                      {"type": "response.output_item.done", "item": item},
                      {"type": "response." + finish, "response": result}):
            self.tools.event({"type": "response.event", "delegation_id": delegation,
                              "event": event}, 2)
        self.poll()

    def poll(self):
        self.tools.dispatch(self.ws, self.stop)

    def results(self):
        events = [json.loads(c.args[0]) for c in self.ws.send.call_args_list]
        return [json.loads(e["item"]["output"]) for e in events if e["type"] == "response.item.create"]


def test_prompt_and_tool_schema():
    config = delegation_config()["responses"]
    assert "tool_choice" not in config
    assert not config["parallel_tool_calls"]
    assert "офисный робот-помощник МФТИ" in LIVE_PROMPT
    tools = {t["name"]: t["parameters"] for t in config["tools"]}
    assert set(tools) == {"wave_hand", "start_tracking", "stop_tracking",
                          "tracking_status", "inspect_scene", "end_dialog"}
    for key in ("inspect_scene", "end_dialog", "stop_tracking", "tracking_status"):
        assert tools[key] == {"type": "object", "properties": {}, "required": [],
                              "additionalProperties": False}


def test_only_delegation_can_end_the_conversation():
    ex = Exchange()
    for phrase in ("Помаши!", "Перестань следить", "Заканчиваем диалог", "Пока!"):
        ex.tools.event({"type": "session.input_transcript.delta", "delta": phrase}, 1)
        ex.poll()
    ex.call("end_dialog", {}, begin=False)
    assert not ex.stop.is_set()
    ex.port.request.assert_not_called()
    ex.ws.send.assert_not_called()
    ex.call("end_dialog", {}, uid="2")
    assert ex.stop.is_set()
    assert ex.tools.ended_by_user
    assert ex.results() == [{"status": "closing"}]
    assert ex.ws.send.call_count == 1


@pytest.mark.parametrize("name,args", [
    ("end_dialog", {"user_request": "Конец"}), ("inspect_scene", {"view": "front"}),
    ("start_tracking", {"target_name": []}), ("wave_hand", {"intent": "other"}),
    ("tracking_status", None), ("stop_tracking", {"x": 1}),
])
def test_bad_arguments_are_never_dispatched(name, args):
    ex = Exchange()
    ex.call(name, args)
    assert ex.results() == [{"status": "invalid_arguments"}]
    ex.port.request.assert_not_called()
    assert not ex.stop.is_set()


@pytest.mark.parametrize("state", ["failed", "incomplete", "cancelled"])
def test_failed_response_cannot_act(state):
    ex = Exchange()
    ex.call("wave_hand", {"intent": "requested"}, finish=state)
    ex.port.request.assert_not_called()


def test_replayed_results_are_ignored_even_after_reconnect():
    ex = Exchange()
    ex.call("wave_hand", {"intent": "requested"})
    ex.call("wave_hand", {"intent": "requested"})
    ex.ws.send.assert_not_called()
    ex.port.request.return_value.set_result({"status": "accepted", "settled": True})
    ex.poll()
    ex.call("wave_hand", {"intent": "requested"}, uid="2")
    assert ex.results()[-1]["status"] == "already_requested"
    ex.tools.disconnect()
    ex.call("wave_hand", {"intent": "requested"})
    ex.port.request.assert_called_once_with("wave_hand", {"intent": "requested"})


def test_image_delegation_cannot_request_another_action():
    ex = Exchange()
    ex.port.request.return_value.set_result({"status": "camera_unavailable"})
    ex.call("inspect_scene", {}, delegation="visual")
    ex.call("wave_hand", {"intent": "requested"}, uid="2", delegation="visual")
    ex.call("end_dialog", {}, uid="3", delegation="visual")
    assert not ex.stop.is_set()
    assert [r["status"] for r in ex.results()] == [
        "camera_unavailable", "visual_question_only", "visual_question_only"]
    ex.port.request.assert_called_once_with("inspect_scene", {})


def test_external_result_never_terminates_voice():
    ex = Exchange()
    ex.port.request.return_value.set_result({"status": "closing"})
    ex.call("stop_tracking", {})
    assert not ex.stop.is_set()
    assert not ex.tools.ended_by_user
