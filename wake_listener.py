"""Dependency-free utterance VAD and wake/command state machine.

PCM is mono signed 16-bit at 16 kHz. All methods run under the caller's lock;
neither audio devices, networking nor wall-clock sleeps belong here.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Utterance:
    purpose: str
    request_id: str
    generation: int
    pcm: bytes
    image: Optional[str] = None


class UtteranceVAD:
    def __init__(self, *, threshold=450, pre_roll_ms=300, min_speech_ms=200,
                 silence_ms=600, max_seconds=3):
        self.threshold = threshold
        self.pre_roll_ms = pre_roll_ms
        self.min_speech_ms = min_speech_ms
        self.silence_ms = silence_ms
        self.max_ms = max_seconds * 1000
        self.reset()

    def reset(self):
        self.pre = deque()
        self.pre_ms = 0.0
        self.parts = []
        self.elapsed_ms = self.speech_ms = self.quiet_ms = 0.0
        self.started = False

    def feed(self, pcm: bytes, rms: int) -> Optional[bytes]:
        duration = len(pcm) / 32.0
        voiced = rms >= self.threshold
        if not self.started:
            if not voiced:
                self.pre.append(pcm)
                self.pre_ms += duration
                while self.pre and self.pre_ms > self.pre_roll_ms:
                    self.pre_ms -= len(self.pre.popleft()) / 32.0
                return None
            self.started = True
            self.parts = list(self.pre)
            self.elapsed_ms = self.pre_ms
            self.pre.clear()
        # Bound bytes exactly, including the pre-roll, even for oversized blocks.
        available = max(0, int((self.max_ms - self.elapsed_ms) * 32))
        part = pcm[:available - available % 2]
        self.parts.append(part)
        used_ms = len(part) / 32.0
        self.elapsed_ms += used_ms
        if voiced:
            self.speech_ms += used_ms
            self.quiet_ms = 0.0
        else:
            self.quiet_ms += used_ms
        end = self.quiet_ms >= self.silence_ms or self.elapsed_ms >= self.max_ms
        if not end:
            return None
        result = b"".join(self.parts) if self.speech_ms >= self.min_speech_ms else b""
        self.reset()
        return result

    def finish(self) -> bytes:
        result = b"".join(self.parts) if self.speech_ms >= self.min_speech_ms else b""
        self.reset()
        return result


class WakeListener:
    """One wake probe and one following command at a time, with echo exclusion."""

    CAPTURE_STATES = {"listen", "wait_command", "command_recording", "manual"}

    def __init__(self, config=None):
        cfg = config or {}
        self.enabled = bool(cfg.get("wake_enabled", True))
        self.command_threshold = int(cfg.get("silence_rms", 450))
        self.wake_threshold = int(cfg.get("wake_rms_threshold", self.command_threshold))
        # A single short wake word has a shorter voiced region than a query.
        self.minimum = int(cfg.get("wake_min_speech_ms", 80))
        self.command_minimum = int(cfg.get("min_speech_ms", 200))
        self.pre_roll = int(cfg.get("wake_pre_roll_ms", 300))
        self.guard = float(cfg.get("wake_playback_guard_ms", 350)) / 1000
        self.command_timeout = float(cfg.get("wake_command_timeout_seconds", 8))
        self.request_timeout = float(cfg.get("wake_request_timeout_seconds", 180))
        self.wake_options = dict(threshold=self.wake_threshold, pre_roll_ms=self.pre_roll,
                                 min_speech_ms=self.minimum,
                                 silence_ms=int(cfg.get("wake_silence_ms", 600)),
                                 max_seconds=float(cfg.get("wake_max_seconds", 3)))
        self.command_options = dict(threshold=self.command_threshold, pre_roll_ms=self.pre_roll,
                                    min_speech_ms=self.command_minimum,
                                    silence_ms=int(cfg.get("wake_command_silence_ms", 1000)),
                                    max_seconds=float(cfg.get("wake_command_max_seconds", 20)))
        self.manual_options = dict(threshold=self.command_threshold, pre_roll_ms=self.pre_roll,
                                   min_speech_ms=self.command_minimum,
                                   silence_ms=int(cfg.get("silence_ms", 700)),
                                   max_seconds=float(cfg.get("max_record_seconds", 25)))
        self.generation = self.epoch = self.serial = 0
        self.protocol_ready = False
        self.state = "offline"
        self.active_id = None
        self.deadline = None
        self.vad = UtteranceVAD(**self.wake_options)
        self.audio_started = self.audio_finished = self.server_finished = False
        self.image = None

    @property
    def threshold(self):
        # Diagnostics must describe the VAD currently accepting audio.
        return self.vad.threshold

    @property
    def capture_gate(self):
        return self.generation, self.epoch, self.state in self.CAPTURE_STATES

    def _set(self, state, options=None):
        self.state = state
        self.epoch += 1
        self.vad = UtteranceVAD(**(options or self.wake_options))

    def _reset_turn(self):
        self.active_id = None
        self.deadline = None
        self.audio_started = self.audio_finished = self.server_finished = False
        self.image = None

    def connect(self, now):
        self.generation += 1
        self.protocol_ready = False
        self._reset_turn()
        self._set("wait_hello")

    def disconnect(self):
        self.generation += 1
        self.protocol_ready = False
        self._reset_turn()
        self._set("offline")

    def hello(self, protocol, wake_enabled, now):
        self.protocol_ready = protocol == 2 and wake_enabled is True
        if self.state in {"wait_hello", "disabled"}:
            self._set("listen" if self.enabled and self.protocol_ready else "disabled")

    def _arm(self):
        self._reset_turn()
        self._set("listen" if self.enabled and self.protocol_ready else "disabled")

    def cancel(self, now):
        self.generation += 1
        self._arm()

    def manual_start(self, now, image=None):
        self.cancel(now)
        self.image = image
        # Manual interruption also needs to exclude the old speaker's tail.
        self.deadline = now + self.guard
        self._set("manual_guard", self.manual_options)

    def _submit(self, purpose, pcm, now):
        self.serial += 1
        self.active_id = f"g{self.generation}-r{self.serial}"
        self.audio_started = self.audio_finished = self.server_finished = False
        result = Utterance(purpose, self.active_id, self.generation, pcm, self.image)
        self.deadline = now + (15 if purpose == "wake" else self.request_timeout)
        self._set("probe_pending" if purpose == "wake" else "command_pending")
        return result

    def feed(self, pcm, rms, now):
        watchdog_result = self.tick(now)
        if isinstance(watchdog_result, Utterance):
            return watchdog_result
        if self.state not in self.CAPTURE_STATES:
            return None
        state = self.state
        utterance = self.vad.feed(pcm, rms)
        if utterance is None:
            if state == "wait_command" and self.vad.started:
                # A single, absolute wall deadline also handles an unplugged mic.
                self.state = "command_recording"
                self.deadline = now + self.command_options["max_seconds"]
            return None
        if not utterance:
            if state == "manual":
                self._arm()
            return None
        return self._submit("wake" if state == "listen" else "command", utterance, now)

    def manual_finish(self, now):
        if self.state == "manual_guard":
            self._arm()
            return None
        if self.state != "manual":
            return None
        pcm = self.vad.finish()
        if not pcm:
            self._arm()
            return None
        return self._submit("command", pcm, now)

    def matches(self, request_id, generation=None):
        return bool(self.active_id and request_id == self.active_id and
                    (generation is None or generation == self.generation))

    def wake_result(self, request_id, matched, now):
        if self.state != "probe_pending" or not self.matches(request_id):
            return
        if not matched:
            self._arm()
            return
        self.deadline = now + 15
        self._set("ack")

    def audio_start(self, request_id, purpose, now):
        if not self.matches(request_id):
            return False
        if purpose == "wake_ack":
            return self.state == "ack"
        if purpose != "command" or self.state not in {"command_pending", "reply"}:
            return False
        self.audio_started = True
        self.audio_finished = False
        self._set("reply")
        return True

    def playback_complete(self, request_id, purpose, generation, now):
        if not self.matches(request_id, generation):
            return
        if purpose == "wake_ack" and self.state == "ack":
            self.deadline = now + self.guard
            self._set("ack_guard")
        elif purpose == "command" and self.state in {"reply", "command_pending"}:
            self.audio_finished = True
            if self.server_finished:
                self._reply_guard(now)

    def _reply_guard(self, now):
        self.deadline = now + self.guard
        self._set("reply_guard")

    def idle(self, request_id, now):
        if not self.matches(request_id):
            return
        if self.state in {"command_pending", "reply"}:
            self.server_finished = True
            if not self.audio_started or self.audio_finished:
                self._reply_guard(now)

    def error(self, request_id, now):
        if self.matches(request_id):
            # The client stops/invalidates queued playback before calling this.
            self._reply_guard(now)

    def tick(self, now):
        """Return True on request timeout, or a watchdog-finished Utterance."""
        if self.deadline is None or now < self.deadline:
            return False
        if self.state == "ack_guard":
            self.deadline = now + self.command_timeout
            self._set("wait_command", self.command_options)
        elif self.state == "reply_guard":
            self._arm()
        elif self.state == "manual_guard":
            self.deadline = now + self.manual_options["max_seconds"]
            self._set("manual", self.manual_options)
        elif self.state == "wait_command":
            self._arm()
        elif self.state in {"command_recording", "manual"}:
            # Finish useful audio at the absolute limit, even if capture stopped.
            pcm = self.vad.finish()
            if pcm:
                return self._submit("command", pcm, now)
            self._arm()
        else:
            self.generation += 1
            # Caller cancels speaker/network before this guard expires.
            self._reply_guard(now)
            return True
        return False
