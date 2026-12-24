"""End-to-end local ROS tests, with a real HTTP server and a fake G1/Live transport."""
import base64
import json
import threading
import time
from contextlib import contextmanager
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener

import pytest
from rclpy.executors import SingleThreadedExecutor
from rclpy.parameter import Parameter
from std_msgs.msg import String
from std_srvs.srv import Trigger

from g1_voice_dialog import narration, presentation_node
from g1_voice_dialog_interfaces.srv import PresentationCommand
from test_ros_dialog import PCM, graph, until

SLIDES = [
    dict(title="Кекс", notes="Первый абзац доклада.\nВторой абзац доклада.", text="Заголовок"),
    dict(title="Финал", notes="", text="Спасибо за внимание!"),
]


@contextmanager
def show(monkeypatch, *, enabled=True, preview=False, interactive=True):
    monkeypatch.setattr(narration, "QUIET_SECONDS", 0.06)
    frames = [f"png-{n + 1}".encode() for n in range(len(SLIDES))]
    monkeypatch.setattr(presentation_node, "render", lambda path: (SLIDES, frames))
    with graph(monkeypatch, presentation=enabled, interactive=interactive) as (node, peers, bench):
        screen = presentation_node.PresentationNode(namespace=node.get_namespace(), parameter_overrides=[
            Parameter("port", value=0), Parameter("preview", value=preview)])
        screen.keyboard = None
        executor = SingleThreadedExecutor()
        executor.add_node(screen)
        thread = threading.Thread(target=executor.spin)
        thread.start()
        try:
            api = Operator(screen, peers)
            until(api.control.service_is_ready)
            until(api.context.service_is_ready)
            until(lambda: bench.standby)
            if enabled:
                until(lambda: screen.count_publishers(screen.narrated_sub.topic_name))
            yield api, bench, peers
        finally:
            executor.shutdown()
            thread.join(3)
            screen.destroy_node()


class Operator:
    def __init__(self, screen, peers):
        self.screen = screen
        self.url = f"http://127.0.0.1:{screen.screen.server_port}"
        self.browser = build_opener(ProxyHandler({}))
        self.control = peers.create_client(PresentationCommand, "presentation/command")
        self.context = peers.create_client(Trigger, "presentation/get_context")

    def call(self, cmd, success=True):
        future = self.control.call_async(PresentationCommand.Request(command=cmd))
        until(future.done)
        assert future.result().success is success
        future = self.context.call_async(Trigger.Request())
        until(future.done)
        return json.loads(future.result().message)

    def get(self, path):
        with self.browser.open(self.url + path, timeout=2) as response:
            return response.read()

    def visible(self):
        rev = self.get("/state?seen=").decode()
        assert self.get("/slide/" + rev) == f"png-{self.screen.index + 1}".encode()
        assert self.get("/state?seen=" + rev).decode() == rev
        until(lambda: self.screen.ready)
        return rev


def speak(ws, text, pcm=PCM):
    ws.inject("session.output_transcript.delta", delta=text)
    ws.inject("session.output_audio.delta", delta=base64.b64encode(pcm).decode())


def paragraphs(ws):
    return [event["content"] for event in ws.events("session.commentary.append")]


def test_two_slides_over_dds_then_normal_wake(monkeypatch):
    with show(monkeypatch) as (api, bench, peers):
        assert "абзац" not in api.get("/").decode()
        with pytest.raises(HTTPError):
            api.get("/notes")
        first = api.call("start")
        assert not first["ready"] and first["slide"] == 1
        time.sleep(0.25)
        assert not bench.sockets
        rev = api.visible()
        ws = until(lambda: bench.sockets and bench.sockets[0])
        until(lambda: paragraphs(ws))
        assert ws.sent[0]["session"]["delegation"] == {"type": "client"}
        assert paragraphs(ws) == ["Первый абзац доклада."]
        assert not bench.played and not peers.events
        ws.delegate("wave_hand", intent="requested")
        # A blocked SDK must delay both the next paragraph and the next slide.
        gate = threading.Event()
        bench.speaker.PlayStream.side_effect = lambda *a: (gate.wait(2), bench._play(*a))[1]
        speak(ws, paragraphs(ws)[0])
        time.sleep(0.2)
        assert len(paragraphs(ws)) == 1 and not peers.goals
        gate.set()
        until(lambda: len(paragraphs(ws)) == 2)
        assert paragraphs(ws)[1] == "Второй абзац доклада."
        speak(ws, paragraphs(ws)[1])
        until(lambda: api.screen.index == 1)
        api.visible()
        peers.create_publisher(String, "presentation/narrated", 10).publish(String(data=rev))
        until(lambda: len(paragraphs(ws)) == 3)
        assert paragraphs(ws)[2] == "Спасибо за внимание!"
        assert api.screen.state == "running"
        assert all(not any(base64.b64decode(e["audio"])) for e in ws.events("session.input_audio.append"))
        speak(ws, paragraphs(ws)[2])
        until(lambda: api.screen.state == "finished")
        until(ws.closed.is_set)
        assert bench.played == [PCM] * 3 and not peers.events
        dialog = bench.activate()
        assert dialog.sent[0]["session"]["delegation"]["type"] == "responses"
        assert dialog.result(dialog.delegate("wave_hand", intent="requested"))["settled"]
        dialog.delegate("end_dialog")
        until(dialog.closed.is_set)


def test_pause_mid_slide_resumes_unfinished_paragraph(monkeypatch):
    with show(monkeypatch) as (api, bench, _):
        api.call("start")
        old = api.visible()
        ws = until(lambda: bench.sockets and bench.sockets[0])
        until(lambda: paragraphs(ws))
        speak(ws, paragraphs(ws)[0])
        until(lambda: len(paragraphs(ws)) == 2)
        assert api.call("pause")["state"] == "paused"
        until(ws.closed.is_set)
        api.call("resume")
        assert old != api.visible()
        ws2 = until(lambda: len(bench.sockets) == 2 and bench.sockets[-1])
        until(lambda: paragraphs(ws2))
        assert paragraphs(ws2) == ["Второй абзац доклада."]
        api.call("stop")
        until(ws2.closed.is_set)
        assert api.screen.state == "idle"
        api.call("start")
        api.visible()
        ws3 = until(lambda: len(bench.sockets) == 3 and bench.sockets[-1])
        until(lambda: paragraphs(ws3))
        assert paragraphs(ws3) == ["Первый абзац доклада."]
        ws3.inject("error", error={"code": "private text"})
        until(lambda: api.screen.state == "paused")
        assert api.screen.index == 0


def test_running_dialog_has_priority(monkeypatch):
    with show(monkeypatch) as (api, bench, peers):
        ws = bench.activate()
        api.call("start")
        revision = api.get("/state?seen=").decode()
        api.get("/state?seen=" + revision)
        until(lambda: api.screen.state == "paused")
        assert len(bench.sockets) == 1 and ws.connected and not paragraphs(ws)
        assert ws.result(ws.delegate("tracking_status"))["visible"]
        assert len(peers.events) == 1


def test_preview_does_not_open_live_and_validates_commands(monkeypatch):
    with show(monkeypatch, preview=True) as (api, bench, _):
        api.call("goto 0", False)
        assert api.call("goto 2")["state"] == "paused"
        api.call("next", False)
        assert api.call("previous")["slide"] == 1
        api.call("resume")
        api.visible()
        api.screen.changed -= 10
        until(lambda: api.screen.index == 1)
        api.visible()
        api.screen.screen.seen = ("", 0)
        until(lambda: api.screen.state == "paused")
        assert not bench.sockets
        assert api.call("stop")["slide"] == 1


def test_disabled_by_default(monkeypatch):
    with show(monkeypatch, enabled=False) as (api, bench, _):
        assert bench.presentation is None
        api.call("start")
        revision = api.get("/state?seen=").decode()
        api.get("/state?seen=" + revision)
        api.screen.changed -= 20
        until(lambda: api.screen.state == "paused")
        assert not bench.sockets


def test_no_speech_retries_once_and_pauses(monkeypatch):
    monkeypatch.setattr(narration, "RETRY_SECONDS", 0.2)
    with show(monkeypatch) as (api, bench, _):
        api.call("start")
        api.visible()
        ws = until(lambda: bench.sockets and bench.sockets[0])
        until(lambda: paragraphs(ws))
        speak(ws, "Хорошо.")
        until(lambda: api.screen.state == "paused")
        assert len(ws.events("session.instructions.append")) == 1
        assert len(paragraphs(ws)) == 1 and api.screen.index == 0


def test_manual_navigation_cancels_audio_and_sdk_failure_pauses(monkeypatch):
    with show(monkeypatch) as (api, bench, peers):
        api.call("start")
        api.visible()
        ws = until(lambda: bench.sockets and bench.sockets[0])
        until(lambda: paragraphs(ws))
        api.call("next")
        until(ws.closed.is_set)
        api.visible()
        nxt = until(lambda: len(bench.sockets) == 2 and bench.sockets[-1])
        until(lambda: paragraphs(nxt))
        assert paragraphs(nxt) == ["Спасибо за внимание!"]
        bench.speaker.PlayStream.side_effect = lambda *a: (1, None)
        speak(nxt, paragraphs(nxt)[0])
        until(lambda: api.screen.state == "paused")
        assert api.screen.index == 1 and not peers.goals
        until(nxt.closed.is_set)


def interrupt(bench):
    bench.mic.voiced.set()
    time.sleep(0.06)
    bench.mic.voiced.clear()
    ws = until(lambda: len(bench.sockets) > 1 and bench.sockets[1])
    until(lambda: ws.events("session.input_audio.append"))
    return ws


def request_resume(dialog):
    dialog.inject("session.input_transcript.delta", delta="Продолжай презентацию.")
    dialog.delegate("resume_presentation")
    until(dialog.closed.is_set)


def test_wake_question_and_resume_unplayed_audio(monkeypatch):
    with show(monkeypatch) as (api, bench, peers):
        monkeypatch.setattr(narration, "QUIET_SECONDS", 0.6)
        api.call("start")
        api.visible()
        reader = until(lambda: bench.sockets and bench.sockets[0])
        until(lambda: paragraphs(reader))
        speak(reader, "Первый абзац доклада.")
        until(lambda: bench.played)
        dialog = interrupt(bench)
        assert api.screen.state == "paused" and api.screen.index == 0
        # The continuation arrives on the old socket after the microphone is live.
        rest = PCM * 2
        speak(reader, "Конец первой фразы.", rest)
        until(reader.closed.is_set)
        assert rest not in bench.played
        assert all(not any(base64.b64decode(e["audio"])) for e in reader.events("session.input_audio.append"))
        settings = dialog.sent[0]["session"]
        assert settings["store"] is False
        assert '"current_slide": 1' in settings["instructions"]
        assert "Второй абзац доклада." in settings["instructions"]
        assert "Спасибо за внимание!" in settings["instructions"]
        schema = {t["name"] for t in settings["delegation"]["responses"]["tools"]}
        assert {"resume_presentation", "end_dialog", "tracking_status", "inspect_scene"} <= schema
        assert dialog.result(dialog.delegate("resume_presentation"))["status"] == "no_user_request"
        dialog.inject("session.input_transcript.delta", delta="Что сказано на последнем слайде?")
        speak(dialog, "Спасибо за внимание!")
        assert dialog.result(dialog.delegate("tracking_status"))["visible"]
        assert api.screen.state == "paused"
        request_resume(dialog)
        until(lambda: api.screen.state == "running")
        api.visible()
        resumed = until(lambda: len(bench.sockets) == 3 and bench.sockets[-1])
        until(lambda: paragraphs(resumed))
        assert bench.played.count(rest) == 1
        assert paragraphs(resumed) == ["Второй абзац доклада."]
        assert not peers.goals
        api.call("stop")
        until(resumed.closed.is_set)


def test_interrupted_question_cannot_resume_after_manual_navigation(monkeypatch):
    with show(monkeypatch) as (api, bench, _):
        api.call("start")
        api.visible()
        until(lambda: bench.sockets and paragraphs(bench.sockets[0]))
        dialog = interrupt(bench)
        assert api.screen.state == "paused"
        # A previously issued request must not jump to the operator's new slide.
        dialog.inject("session.input_transcript.delta", delta="Продолжай презентацию.")
        dialog.inject("session.delegation.created", delegation={"target": "responses", "id": "late"})
        assert dialog.result(dialog.delegate("tracking_status"))["visible"]
        assert api.call("next")["slide"] == 2
        until(lambda: dialog.events("session.instructions.append"))
        call = dict(type="function_call", call_id="old", name="resume_presentation", arguments="{}")
        dialog.inject("response.event", delegation_id="late", event={
            "type": "response.completed", "response": {"id": "late", "output": [call]}})
        assert dialog.result("old")["status"] == "slide_changed"
        assert api.screen.state == "paused" and api.screen.index == 1
        assert len(bench.sockets) == 2
        # A fresh request in the same conversation refers to the displayed slide.
        request_resume(dialog)
        until(lambda: api.screen.state == "running")
        assert api.screen.index == 1


def test_manual_pause_qa_and_farewell_leave_slide_paused(monkeypatch):
    with show(monkeypatch) as (api, bench, _):
        page = api.call("goto 2")
        ws = bench.activate()
        settings = ws.sent[0]["session"]
        assert '"current_slide": 2' in settings["instructions"]
        ws.inject("session.input_transcript.delta", delta="Не продолжай презентацию.")
        assert ws.result(ws.delegate("resume_presentation", number=4))["status"] == "invalid_arguments"
        assert api.screen.state == "paused"
        ws.delegate("end_dialog")
        until(ws.closed.is_set)
        until(lambda: bench.standby == 2)
        assert api.screen.state == "paused" and api.screen.revision == page["revision"]
        api.call("stop")
        ordinary = bench.activate()
        assert "current_slide" not in ordinary.sent[0]["session"]["instructions"]
        assert ordinary.result(ordinary.delegate("resume_presentation"))["status"] == "unknown_function"


def test_finished_context_has_no_resume_tool(monkeypatch):
    with show(monkeypatch) as (api, bench, _):
        api.call("goto 2")
        api.call("resume")
        api.visible()
        ws = until(lambda: bench.sockets and bench.sockets[0])
        until(lambda: paragraphs(ws))
        speak(ws, paragraphs(ws)[0])
        until(lambda: api.screen.state == "finished")
        dialog = bench.activate()
        assert "Второй абзац доклада." in dialog.sent[0]["session"]["instructions"]
        assert dialog.result(dialog.delegate("resume_presentation"))["status"] == "unknown_function"
        assert api.screen.state == "finished"


def test_question_before_speech_restarts_current_paragraph(monkeypatch):
    with show(monkeypatch) as (api, bench, _):
        api.call("start")
        api.visible()
        reader = until(lambda: bench.sockets and bench.sockets[0])
        until(lambda: paragraphs(reader))
        speak(reader, paragraphs(reader)[0])
        until(lambda: len(paragraphs(reader)) == 2)
        dialog = interrupt(bench)
        request_resume(dialog)
        until(lambda: api.screen.state == "running")
        api.visible()
        ws = until(lambda: len(bench.sockets) == 3 and bench.sockets[-1])
        until(lambda: paragraphs(ws))
        assert paragraphs(ws) == [paragraphs(reader)[1]]


def test_reading_own_name_cannot_wake(monkeypatch):
    with show(monkeypatch) as (api, bench, _):
        api.call("start")
        api.visible()
        ws = until(lambda: bench.sockets and bench.sockets[0])
        until(lambda: paragraphs(ws))
        ws.inject("session.output_transcript.delta", delta="Меня зовут Кекс.")
        until(lambda: ws.input.empty())
        bench.mic.voiced.set()
        time.sleep(0.06)
        bench.mic.voiced.clear()
        time.sleep(0.25)
        assert len(bench.sockets) == 1 and api.screen.state == "running"


def test_plain_narration_option_keeps_original_behavior(monkeypatch):
    with show(monkeypatch, interactive=False) as (api, bench, _):
        api.call("start")
        api.visible()
        ws = until(lambda: bench.sockets and bench.sockets[0])
        until(lambda: paragraphs(ws))
        bench.mic.voiced.set()
        time.sleep(0.06)
        bench.mic.voiced.clear()
        time.sleep(0.25)
        assert api.screen.state == "running" and len(bench.sockets) == 1
        api.call("pause")
        until(ws.closed.is_set)
        dialog = bench.activate()
        settings = dialog.sent[0]["session"]
        assert "current_slide" not in settings["instructions"]
        assert "resume_presentation" not in str(settings["delegation"])
        dialog.delegate("end_dialog")
        until(dialog.closed.is_set)


def test_lost_screen_stops_speech_and_does_not_skip(monkeypatch):
    with show(monkeypatch) as (api, bench, _):
        api.call("start")
        api.visible()
        ws = until(lambda: bench.sockets and bench.sockets[0])
        until(lambda: paragraphs(ws))
        api.screen.screen.seen = ("", 0)
        until(ws.closed.is_set)
        assert api.screen.state == "paused" and api.screen.index == 0
        assert not bench.played
