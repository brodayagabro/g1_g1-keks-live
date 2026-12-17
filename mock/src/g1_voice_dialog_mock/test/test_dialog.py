"""Exercise the actual VoiceDialog ROS adapters without starting the audio worker."""
import io
import json
import time
from threading import Event
from unittest.mock import Mock
from uuid import uuid4

import pytest
import rclpy
from action_msgs.msg import GoalStatus
from PIL import Image
from rclpy.executors import SingleThreadedExecutor
from rclpy.parameter import Parameter

from g1_voice_dialog.node import VoiceDialog
from g1_voice_dialog.tools import LiveTools
from g1_voice_dialog_interfaces.action import ExecuteRequest
from g1_voice_dialog_interfaces.msg import DialogEvent
from g1_voice_dialog_mock.mock_cv import MockCV
from g1_voice_dialog_mock.mock_main_logic import MockMainLogic


class TestStream:
    __test__ = False

    def __init__(self, camera, clock_ns):
        self.now = clock_ns
        self.closed = False
        self.error = None
        image = Image.new("RGB", (320, 240) if camera.encoding == "mjpeg" else (160, 120))
        data = io.BytesIO()
        image.save(data, format="JPEG")
        self.jpeg = data.getvalue()

    def start(self):
        pass

    def take(self):
        assert not self.closed
        return self.now(), self.jpeg

    def close(self):
        self.closed = True


class Graph:
    def __init__(self):
        self.namespace = "/keks_test_" + uuid4().hex
        self.executor = SingleThreadedExecutor()
        self.voice = VoiceDialog(namespace=self.namespace)
        self.logic = MockMainLogic(namespace=self.namespace, parameter_overrides=[
            Parameter("wave_duration_s", value=0.6)])
        self.cv = MockCV(namespace=self.namespace, stream_factory=TestStream)
        for node in (self.voice, self.logic, self.cv):
            self.executor.add_node(node)

    def until(self, condition, timeout=5):
        deadline = time.monotonic() + timeout
        while not condition():
            assert time.monotonic() < deadline, "ROS condition timed out"
            self.executor.spin_once(timeout_sec=0.02)

    def open(self):
        self.until(lambda: self.voice.events.get_subscription_count() > 0
                   and self.voice.logic.actions.server_is_ready()
                   and self.voice.logic.status.service_is_ready())
        self.dialog = self.voice.open_dialog()
        self.until(lambda: self.logic.session and self.logic.session.session_id == self.dialog.id)

    def result(self, future):
        self.until(future.done)
        return future.result()

    def request(self, name, **args):
        return self.result(self.dialog.request(name, args))

    def close(self):
        if self.voice.current:
            self.dialog.finish("shutdown")
            self.until(lambda: self.voice.current is None and self.logic.session is None
                       and self.logic.wave is None)
        self.voice.close()
        self.executor.shutdown()
        for node in (self.cv, self.logic, self.voice):
            node.destroy_node()


@pytest.fixture
def graph():
    rclpy.init(args=[])
    graph = Graph()
    try:
        graph.open()
        yield graph
    finally:
        graph.close()
        rclpy.try_shutdown()


def test_both_images_and_camera_disconnect(graph):
    graph.until(lambda: len(graph.voice.scene.frames) == 2)
    result = graph.request("inspect_scene")
    assert result["status"] == "ok"
    assert result["sizes"] == {"front": [320, 240], "down": [160, 120]}
    assert len(result["image_parts"]) == 4

    for view, expected in (("front", "partial"), ("down", "camera_unavailable")):
        stream = graph.cv.streams[view]
        stream.error = "simulated disconnect"
        graph.until(lambda: stream.closed)
        expired = time.monotonic() + 1.1
        graph.until(lambda: time.monotonic() > expired)
        result = graph.request("inspect_scene")
        assert result["status"] == expected
        if expected == "partial":
            assert result["views"] == ["down"]


def test_tracking_command_status_and_stop(graph):
    assert graph.request("tracking_status")["status"] == "stopped"
    for args, name in (({}, ""), ({"target_name": "Example"}, "Example")):
        start = graph.request("start_tracking", **args)
        assert start["status"] == "tracking" and "имитация" in start["reason"].lower()
        assert not start["turn_ready"] and not start["settled"]
        assert graph.logic.session.target == name
        state = graph.request("tracking_status")
        assert state["status"] == "tracking" and "имитация" in state["reason"].lower()
        assert not state["visible"] and not state["turn_ready"]
        stop = graph.request("stop_tracking")
        assert stop["status"] == "stopped" and "имитация" in stop["reason"].lower()
        assert graph.request("tracking_status")["status"] == "stopped"


def test_wave_is_nonblocking_and_never_physically_confirmed(graph):
    wave = graph.dialog.request("wave_hand", {"intent": "requested"})
    graph.until(lambda: graph.logic.wave is not None)
    assert graph.request("tracking_status")["status"] == "stopped"
    assert not wave.done()
    result = graph.result(wave)
    assert result["status"] == "simulated"
    assert "рука не двигалась" in result["reason"]
    assert result["settled"] is False and result["turn_ready"] is False


def test_simulation_reason_survives_the_voice_tool_protocol(graph):
    tools = LiveTools(graph.dialog)
    socket, stop = Mock(), Event()
    tools.event({"type": "session.delegation.created",
                 "delegation": {"target": "responses", "id": "test"}}, time.monotonic())
    call = {"type": "function_call", "status": "completed", "call_id": "wave",
            "name": "wave_hand", "arguments": json.dumps({"intent": "requested"})}
    tools.event({"type": "response.event", "delegation_id": "test", "event": {
        "type": "response.completed", "response": {"id": "test", "output": [call]},
    }}, time.monotonic())
    tools.dispatch(socket, stop)
    graph.until(lambda: graph.logic.wave is not None)
    graph.until(lambda: not graph.voice.logic.pending)
    tools.dispatch(socket, stop)
    sent = [json.loads(c.args[0]) for c in socket.send.call_args_list]
    assert [event["type"] for event in sent] == ["response.item.create", "response.create"]
    item = sent[0]["item"]
    assert item["type"] == "function_call_output" and item["call_id"] == "wave"
    result = json.loads(item["output"])
    assert result["status"] == "simulated" and "рука не двигалась" in result["reason"]
    assert not result["settled"] and not result["turn_ready"]


def test_greeting_dispatches_early_and_cannot_start_a_second_wave(graph):
    assert graph.request("wave_hand", intent="greeting") == {"status": "dispatched"}
    graph.until(lambda: graph.logic.wave is not None)
    assert graph.request("wave_hand", intent="requested")["status"] == "rejected"
    graph.until(lambda: not graph.voice.logic.pending)
    assert graph.logic.wave is None
    assert graph.dialog.next_notice() is None


def test_finish_drops_tracking_and_pending_wave_for_this_session(graph):
    graph.request("start_tracking", target_name="Example")
    wave = graph.dialog.request("wave_hand", {"intent": "requested"})
    graph.until(lambda: graph.logic.wave is not None)
    old = graph.dialog
    old.finish("end_dialog")
    assert graph.result(wave)["status"] == "cancelled"
    graph.until(lambda: graph.logic.wave is None and graph.logic.session is None)
    graph.open()
    assert graph.request("tracking_status")["status"] == "stopped"
    assert graph.result(old.request("start_tracking", {}))["status"] == "cancelled"
    graph.voice.events.publish(DialogEvent(session_id=old.id, event=DialogEvent.ENDED))
    assert graph.request("start_tracking")["status"] == "tracking"
    graph.dialog.finish("error", "test_error")
    graph.until(lambda: graph.logic.session is None)


def test_cancel_action_while_dialog_stays_open(graph):
    actions = graph.voice.logic.actions
    handle = graph.result(actions.send_goal_async(ExecuteRequest.Goal(
        session_id=graph.dialog.id, command="wave_hand", intent="requested")))
    assert handle.accepted
    graph.until(lambda: graph.logic.wave is not None)
    result = handle.get_result_async()
    assert graph.result(handle.cancel_goal_async()).goals_canceling
    reply = graph.result(result)
    assert reply.status == GoalStatus.STATUS_CANCELED
    assert reply.result.status == "cancelled" and not reply.result.settled
    assert graph.request("tracking_status")["status"] == "stopped"


def test_invalid_requests_are_rejected(graph):
    for session, command, intent in [
        ("other", "start_tracking", ""), (graph.dialog.id, "move", ""),
        (graph.dialog.id, "wave_hand", ""), (graph.dialog.id, "stop_tracking", "greeting"),
    ]:
        goal = ExecuteRequest.Goal(session_id=session, command=command, intent=intent)
        assert not graph.result(graph.voice.logic.actions.send_goal_async(goal)).accepted
    assert graph.request("tracking_status")["status"] == "stopped"


def test_isolated_namespace_and_no_motor_topics(graph):
    with pytest.raises(ValueError):
        MockMainLogic(namespace="/")
    for node in (graph.cv, graph.logic):
        assert node.get_namespace() == graph.namespace
        outputs = node.get_publisher_names_and_types_by_node(node.get_name(), graph.namespace)
        for name, _ in outputs:
            assert name in ("/rosout", "/parameter_events") or name.startswith((
                graph.namespace + "/cv/", graph.namespace + "/main_logic/execute/_action/"))
