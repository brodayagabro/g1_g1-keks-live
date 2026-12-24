"""Slide selection over the production ROS service, with a stub Live socket and speaker."""
import json
import pytest

import test_ros_presentation as t
from test_ros_dialog import until
from g1_voice_dialog.tools import valid_arguments
from g1_voice_dialog.prompts import delegation_config
from g1_voice_dialog.questions import Question


def select(ws, action, number=1, resume=False):
    ws.inject("session.input_transcript.delta", delta="Переключи слайд.")
    return ws.result(ws.delegate("navigate_slides", action=action, number=number, resume=resume))


def updates(ws):
    return [json.loads(e["content"].split("\n")[-1]) for e in ws.events("session.instructions.append")
            if "current_slide" in e["content"]]


@pytest.mark.parametrize("bad", [
    {"action": "goto", "number": True, "resume": False},
    {"action": "goto", "number": 0, "resume": True},
    {"action": "next", "number": -1, "resume": False},
    {"action": "goto", "number": 1.0, "resume": False},
    {"action": "stop", "number": 1, "resume": True},
    {"action": "goto", "number": 1, "resume": "false"},
    {"action": "previous", "number": 1, "resume": False, "extra": 1},
])
def test_bad_commands(bad):
    assert not valid_arguments("navigate_slides", bad)


def test_schema_only_in_questions():
    assert "navigate_slides" not in str(delegation_config())
    config = delegation_config(navigate=True, resume=True)["responses"]
    nav = next(t for t in config["tools"] if t["name"] == "navigate_slides")
    assert nav["strict"] and not config["parallel_tool_calls"]
    assert set(nav["parameters"]["required"]) == {"action", "number", "resume"}


def test_large_slide_updates_fit_live_limit_without_losing_text():
    slides = [dict(title=f"Page {n}", notes="Данные. " * 500, text="МФТИ" * 1000)
              for n in range(6)]
    q = Question.build(dict(state="paused", slide=1, revision="a", show_id="show", slides=slides))
    new = q.updated(dict(state="paused", slide=6, revision="b", sequence=1, show_id="show"))
    chunks = list(new.updates(q.included))
    assert len(chunks) > 1 and all(len(c.encode()) < 500 for c in chunks)
    assert json.loads("".join(c.split("\n", 1)[1] for c in chunks[:-1])) == new.current
    assert list(new.updates({6})) == [new.update_message()]


def test_questions_change_current_slide_and_resume_on_selection(monkeypatch):
    with t.show(monkeypatch) as (api, bench, peers):
        api.call("start")
        api.visible()
        reader = until(lambda: bench.sockets and bench.sockets[0])
        until(lambda: t.paragraphs(reader))
        t.speak(reader, t.paragraphs(reader)[0])
        until(lambda: len(t.paragraphs(reader)) == 2)
        ws = t.interrupt(bench)
        initial = api.screen.revision
        assert ws.result(ws.delegate("navigate_slides", action="next", number=1,
                                     resume=False))["status"] == "no_user_request"
        assert select(ws, "previous", resume=True)["status"] == "out_of_range"
        assert api.screen.revision == initial and ws.connected
        assert select(ws, "next")["current_slide"] == 2
        assert api.screen.index == 1 and api.screen.state == "paused"
        material = json.loads(ws.sent[0]["session"]["instructions"].splitlines()[-1])
        by_slide = {s["slide"]: s for s in material["slides"]}
        assert by_slide[updates(ws)[-1]["current_slide"]]["text"] == "Спасибо за внимание!"
        assert ws.result(ws.delegate("tracking_status"))["visible"]
        assert select(ws, "previous")["current_slide"] == 1
        assert "Второй абзац" in by_slide[updates(ws)[-1]["current_slide"]]["notes"]
        assert [x["current_slide"] for x in updates(ws)] == [2, 1]
        assert len(bench.sockets) == 2 and not peers.goals
        t.request_resume(ws)
        until(lambda: api.screen.state == "running")
        api.visible()
        resumed = until(lambda: len(bench.sockets) == 3 and bench.sockets[-1])
        until(lambda: t.paragraphs(resumed))
        assert t.paragraphs(resumed) == ["Первый абзац доклада."]


def test_multi_step_and_combined_request_after_finish(monkeypatch):
    slides = [dict(title=f"Page {n}", notes=f"Page number {n}.", text=str(n)) for n in range(1, 6)]
    monkeypatch.setattr(t, "SLIDES", slides)
    with t.show(monkeypatch) as (api, bench, peers):
        api.call("goto 5")
        api.call("resume")
        api.visible()
        reader = until(lambda: bench.sockets and bench.sockets[0])
        until(lambda: t.paragraphs(reader))
        t.speak(reader, t.paragraphs(reader)[0])
        until(lambda: api.screen.state == "finished")
        ws = bench.activate()
        for action, number, expected in [("previous", 2, 3), ("first", 1, 1), ("last", 1, 5),
                                         ("goto", 2, 2), ("next", 2, 4)]:
            answer = select(ws, action, number)
            assert answer["status"] == "selected" and answer["current_slide"] == expected
            assert updates(ws)[-1]["current_slide"] == expected
            assert api.screen.index == expected - 1 and ws.connected
            assert api.screen.state == "paused"
        assert select(ws, "goto", 99, True)["status"] == "out_of_range"
        assert api.screen.index == 3 and ws.connected
        assert select(ws, "goto", 3, True)["status"] == "resuming"
        until(ws.closed.is_set)
        until(lambda: api.screen.state == "running")
        assert api.screen.index == 2
        api.visible()
        resumed = until(lambda: len(bench.sockets) == 3 and bench.sockets[-1])
        until(lambda: t.paragraphs(resumed))
        assert t.paragraphs(resumed) == ["Page number 3."] and not peers.goals


def test_manual_selection_reconnect_and_stop(monkeypatch):
    with t.show(monkeypatch) as (api, bench, _):
        first = api.call("goto 1")
        ws = bench.activate()
        api.call("next")
        until(lambda: updates(ws))
        assert updates(ws)[-1]["current_slide"] == 2
        api.call("select " + first["revision"] + " 1", success=False)
        assert api.screen.index == 1
        ws.inject("session.closed", reason="connection_lost")
        new = until(lambda: len(bench.sockets) == 2 and bench.sockets[-1])
        until(lambda: new.sent)
        assert '"current_slide": 2' in new.sent[0]["session"]["instructions"]
        api.call("stop")
        until(lambda: new.events("session.instructions.append"))
        assert select(new, "first")["status"] == "unknown_function"
        assert api.screen.state == "idle" and new.connected


def test_gate_outside_presentation(monkeypatch):
    with t.show(monkeypatch) as (api, bench, _):
        ws = bench.activate()
        assert "navigate_slides" not in str(ws.sent[0]["session"]["delegation"])
        assert select(ws, "last")["status"] == "unknown_function"
        assert api.screen.state == "idle"
