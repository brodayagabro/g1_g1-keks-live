"""Exercise the real presentation queues with virtual SDK delays, without G1 audio."""
import queue
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from g1_voice_dialog import audio, narration

BLOCK = b"\xe8\x03" * 1280  # 80 ms of test data


class Clock:
    def __init__(self):
        self.now = 10.0
        self.stop = Event()
        self.interrupt_wait = False

    def monotonic(self):
        return self.now

    def sleep(self, duration):
        self.now += duration

    def wait(self, duration):
        if not self.stop.is_set():
            if self.interrupt_wait and duration > 0:
                self.sleep(duration / 2)
                self.stop.set()
            else:
                self.sleep(duration)
        return self.stop.is_set()

    def is_set(self):
        return self.stop.is_set()

    def set(self):
        self.stop.set()


class Speaker:
    def __init__(self, clock, delays):
        self.clock = clock
        self.delays = iter(delays)
        self.starts = []
        self.blocks = []
        self.stops = []

    def PlayStream(self, app, stream, block):
        self.starts.append(self.clock.now - 10)
        self.blocks.append(block)
        self.clock.sleep(next(self.delays))
        return 0, None

    def PlayStop(self, app):
        self.stops.append(self.clock.now - 10)


def test_dialog_and_presentation_share_timing_even_after_a_late_rpc(monkeypatch):
    # A slow third call delays the following block. The fifth must not play in a burst.
    delays = [0.005, 0.021, 0.110, 0.012, 0.004]
    blocks = [BLOCK] * 4 + [BLOCK[:640]]
    expected = [0, 0.080, 0.160, 0.270, 0.350]
    for mode in ("dialog", "presentation"):
        clock = Clock()
        monkeypatch.setattr(audio, "time", clock)
        device = Speaker(clock, delays)
        echo = Mock()
        if mode == "dialog":
            items = deque(blocks)

            def get(timeout):
                if items:
                    return items.popleft()
                clock.set()
                raise queue.Empty()

            errors = []
            audio.play_live(device, echo, SimpleNamespace(get=get), clock, Event(), errors)
            assert not errors
        else:
            with ThreadPoolExecutor(max_workers=1) as pool:
                output = narration.Playback(device, clock, pool, SimpleNamespace(echo=echo))
                output.push(b"".join(blocks))
            output.drain()
            assert len(output.pending) == 1
            output.speaker.finish()
            assert output.drain() and not output.pending
            assert clock.now - 10 == pytest.approx(0.370)
        assert device.starts == pytest.approx(expected)
        assert device.blocks == blocks
        assert [call.args[0] for call in echo.rendered.call_args_list] == blocks


def test_interrupted_wait_and_second_pause_preserve_unplayed_blocks(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(audio, "time", clock)
    clock.interrupt_wait = True
    device = Speaker(clock, [0.005] * 4)
    blocks = [bytes([v, 3]) * 1280 for v in range(4)]
    echo = Mock()
    monitor = SimpleNamespace(echo=echo)
    with ThreadPoolExecutor(max_workers=1) as pool:
        output = narration.Playback(device, clock, pool, monitor)
        output.push(b"".join(blocks))
    output.speaker.finish()
    assert device.blocks == blocks[:1]
    assert list(output.held) == blocks[1:]
    assert echo.rendered.call_count == 1

    def collected(self, *args):
        self.valid = True
        self.finished.set()

    monkeypatch.setattr(narration.Remainder, "_collect", collected)
    tail = narration.Remainder(None, output.held, "cue", "", 0, "")
    assert tail.finished.wait(2)
    clock.stop.clear()
    tail.play(device, clock, monitor)
    assert list(tail.blocks) == blocks[2:]
    clock.stop.clear()
    clock.interrupt_wait = False
    assert tail.play(device, clock, monitor)
    assert device.blocks == blocks
    assert device.starts == pytest.approx([0, 0.08, 0.16, 0.24])
    assert device.stops == pytest.approx([0.16, 0.32])
    assert [call.args[0] for call in echo.rendered.call_args_list] == blocks


def test_speaker_failure_is_not_an_acknowledgement(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(audio, "time", clock)
    device = Mock()
    device.PlayStream.return_value = (7, None)
    with ThreadPoolExecutor(max_workers=1) as pool:
        output = narration.Playback(device, clock, pool, None)
        output.push(BLOCK)
    with pytest.raises(RuntimeError, match="7"):
        output.drain()
