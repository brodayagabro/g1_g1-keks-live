"""Local Vosk activation. Only complete wake utterances reach the recognizer."""
import audioop
import json
import statistics
import time
from collections import deque
from typing import Optional

from .audio import RATE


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


def phrase_recognizer(model, phrase):
    import vosk

    grammar = json.dumps([phrase, "[unk]"], ensure_ascii=False)
    rec = vosk.KaldiRecognizer(model, RATE, grammar)
    rec.SetWords(True)
    return rec


def matches_phrase(rec, utterance, phrase):
    rec.Reset()
    complete = rec.AcceptWaveform(utterance)
    result = json.loads(rec.Result() if complete else rec.FinalResult())
    words = result.get("result", [])
    candidate = result.get("text") == phrase and len(words) == len(phrase.split())
    score = min(word.get("conf", 0) for word in words) if candidate else 0
    return candidate and score >= 0.60


def wait_wake(model, mic, threshold, shutdown, presentation=None, *, monitor=None):
    rec = phrase_recognizer(model, "кекс")
    vad = UtteranceVAD(threshold=threshold, pre_roll_ms=300, min_speech_ms=60,
                       silence_ms=450, max_seconds=3)
    if monitor is None:
        print(f"[WAKE] Жду «Кекс». Микрофон {mic.device}, порог {threshold}.")
    peak = 0
    next_report = time.monotonic() + 15
    while not shutdown.is_set():
        if presentation is not None and presentation.pending.is_set():
            return False
        pcm = mic.read()
        if pcm is None:
            continue
        if monitor is not None:
            pcm = monitor.echo.clean(pcm)
            if time.monotonic() < monitor.guard_until:
                vad.reset()
                continue
        level = audioop.rms(pcm, 2)
        peak = max(peak, level)
        utterance = vad.feed(pcm, level)
        if utterance and matches_phrase(rec, utterance, "кекс"):
            return True
        if monitor is None and time.monotonic() >= next_report:
            print(f"[MIC] Ожидание, пиковый RMS за 15 с: {peak}.")
            peak = 0
            next_report = time.monotonic() + 15
    return False


def calibrate(mic, shutdown):
    initial = []
    while len(initial) < 30 and not shutdown.is_set():
        frame = mic.read()
        if frame is not None:
            initial.append(audioop.rms(frame, 2))
    if not initial:
        return 80
    return max(80, min(270, round(statistics.median(initial) * 2.5 + 35)))
