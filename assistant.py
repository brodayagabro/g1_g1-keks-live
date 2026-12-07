"""Hands-free duplex GPT Live conversation on a Unitree G1."""
import audioop
import base64
import json
import os
import queue
import select
import signal
import statistics
import sys
import time
import threading
import uuid
import wave
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

import vosk
import websocket
from unitree_sdk2py.core.channel import ChannelFactoryInitialize
from unitree_sdk2py.g1.audio.g1_audio_client import AudioClient

from g1_live_proxy import ENV_FILE, MODEL, connect_live, read_settings, wait_event
from dialog_end import END_PHRASE
from live_tools import LiveTools, WaveHand
from wake_listener import UtteranceVAD
from echo import EchoCanceller
from microphone import Microphone

HERE = Path(__file__).resolve().parent
VOSK_MODEL = Path.home() / "unitree_sdk2_python_custom/example/g1/high_level/vosk-ru"
RATE = 16000
PCM_PER_SEC = RATE * 2
APP = "g1_keks_live"
SILENCE_SECONDS = 60


def phrase_recognizer(model, phrase):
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


def wait_wake(model, mic, threshold):
    rec = phrase_recognizer(model, "кекс")
    vad = UtteranceVAD(threshold=threshold, pre_roll_ms=300, min_speech_ms=60,
                       silence_ms=450, max_seconds=3)
    print(f"[WAKE] Жду «Кекс». Микрофон {mic.device}, порог {threshold}.")
    peak = 0
    next_report = time.monotonic() + 15
    while True:
        pcm = mic.read()
        if pcm is None:
            continue
        level = audioop.rms(pcm, 2)
        peak = max(peak, level)
        utterance = vad.feed(pcm, level)
        if utterance and matches_phrase(rec, utterance, "кекс"):
            return
        if time.monotonic() >= next_report:
            print(f"[MIC] Ожидание, пиковый RMS за 15 с: {peak}.")
            peak = 0
            next_report = time.monotonic() + 15


def play_block(audio, stream_id, pcm):
    code, _ = audio.PlayStream(APP, stream_id, pcm)
    if code != 0:
        raise RuntimeError(f"Динамик G1 вернул код {code}")
    time.sleep(len(pcm) / PCM_PER_SEC)


def play_ack(audio, pcm):
    stream_id = uuid.uuid4().hex
    try:
        for offset in range(0, len(pcm), 6400):
            play_block(audio, stream_id, pcm[offset:offset + 6400])
        time.sleep(0.15)
    finally:
        audio.PlayStop(APP)


def load_prompt_audio(name):
    with wave.open(str(HERE / name), "rb") as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (RATE, 1, 2):
            raise ValueError(f"{name} должен быть моно PCM16, 16 кГц")
        return wav.readframes(wav.getnframes())


def play_live(audio, echo, output, stop, speech, errors):
    quiet = PCM_PER_SEC
    play_until = 0.0
    stream_id = uuid.uuid4().hex
    try:
        while not stop.is_set():
            try:
                pcm = output.get(timeout=0.1)
            except queue.Empty:
                continue
            if audioop.rms(pcm, 2) >= 55:
                if quiet >= PCM_PER_SEC:
                    stream_id = uuid.uuid4().hex
                    print("[SPEAKER] Ответ GPT Live.")
                quiet = 0
            else:
                quiet += len(pcm)
            if quiet > PCM_PER_SEC // 2:
                continue
            if stop.wait(max(0, play_until - time.monotonic())):
                break
            echo.rendered(pcm)
            play_until = time.monotonic() + len(pcm) / PCM_PER_SEC
            code, _ = audio.PlayStream(APP, stream_id, pcm)
            if code != 0:
                raise RuntimeError(f"Динамик G1 вернул код {code}")
            if quiet == 0:
                speech.set()
    except Exception as exc:
        errors.append(exc)
        stop.set()


def open_live(settings, history, stop=None):
    proxy = urlsplit("//" + settings["G1_PROXY_ADDR"])
    auth = (settings["G1_PROXY_USER"], settings["G1_PROXY_PASSWORD"])
    return connect_live(proxy.hostname, proxy.port, auth, settings["OPENAI_API_KEY"].strip(),
                        history=list(history), stop=stop)


def remember(history, role, delta):
    if not delta:
        return
    if not history or history[-1]["role"] != role:
        kind = "input_text" if role == "user" else "output_text"
        history.append({"role": role, "content": [{"type": kind, "text": ""}]})
    part = history[-1]["content"][0]
    part["text"] = (part["text"] + delta)[-2400:]


def exchange(ws, history, incoming, output, stop, speech, tools):
    # All SSL reads and writes belong to this thread. Speaker timing runs independently.
    ws.settimeout(10)
    last_event = time.monotonic()
    while not stop.is_set():
        tools.dispatch(ws, stop, time.monotonic())
        if stop.is_set():
            return
        try:
            packet = incoming.get_nowait()
        except queue.Empty:
            packet = None
        if packet:
            ws.send(json.dumps({"type": "session.input_audio.append",
                                "audio": base64.b64encode(packet).decode("ascii")}))
        if not (ws.sock.pending() or select.select([ws.sock], [], [], 0.015)[0]):
            if time.monotonic() - last_event > 22:
                raise TimeoutError("Live перестал передавать события")
            continue
        message = ws.recv()
        if not message:
            raise ConnectionError("WebSocket закрыт")
        event = json.loads(message)
        last_event = time.monotonic()
        kind = event["type"]
        tools.event(event, last_event)
        if kind == "session.output_audio.delta":
            pcm = base64.b64decode(event["delta"], validate=True)
            if pcm:
                output.put_nowait(pcm)
        elif kind == "session.input_transcript.delta":
            remember(history, "user", event["delta"])
            if event["delta"].strip():
                speech.set()
        elif kind == "session.output_transcript.delta":
            remember(history, "assistant", event["delta"])
        elif kind == "session.closed":
            reason = event.get("reason")
            ws.close(timeout=1)
            if reason in {"connection_lost", "expired"}:
                raise ConnectionError("Сеанс завершён удалённой стороной")
            print("[LIVE] Сеанс закрыт сервером.")
            stop.set()
        elif kind == "error":
            raise RuntimeError(f"Live: {event.get('error', {}).get('code', 'error')}")


def close_live(ws):
    try:
        if ws.connected:
            ws.settimeout(3)
            ws.send(json.dumps({"type": "session.close"}))
            wait_event(ws, "session.closed", 3)
            print("[LIVE] Сеанс закрыт.")
    except (OSError, RuntimeError, ValueError, websocket.WebSocketException):
        print("[NET] Подтверждение закрытия сеанса не получено.")
    finally:
        try:
            ws.close(timeout=1)
        finally:
            ws.shutdown()


def network(settings, incoming, output, stop, online, speech, errors, farewell_due):
    ws = None
    wave_hand = WaveHand()
    has_connected = False
    history = deque(maxlen=32)
    backoff = 1
    try:
        while not stop.is_set():
            try:
                if ws is None:
                    ws = open_live(settings, history, stop)
                    if has_connected:
                        print(f"[LIVE] Связь восстановлена, сообщений контекста: {len(history)}.")
                    has_connected = True
                while not incoming.empty():
                    incoming.get_nowait()
                backoff = 1
                online.set()
                tools = LiveTools(wave_hand)
                try:
                    exchange(ws, history, incoming, output, stop, speech, tools)
                finally:
                    if tools.ended_by_user:
                        farewell_due.set()
                    tools.close()
                    wave_hand.close()
            except websocket.WebSocketBadStatusException:
                raise
            except (OSError, websocket.WebSocketConnectionClosedException,
                    websocket.WebSocketTimeoutException) as exc:
                online.clear()
                if ws is not None:
                    close_live(ws)
                    ws = None
                if not has_connected:
                    raise
                if not stop.is_set():
                    print(f"[NET] {type(exc).__name__}. Восстанавливаю связь.")
                    stop.wait(backoff)
                    backoff = min(backoff * 2, 12)
    except Exception as exc:
        errors.append(exc)
        stop.set()
    finally:
        online.clear()
        if ws is not None:
            close_live(ws)


def conversation(audio, ack, goodbye, settings, mic):
    incoming, output = queue.Queue(maxsize=6), queue.Queue(maxsize=80)
    stop, online = threading.Event(), threading.Event()
    speech = threading.Event()
    farewell_due = threading.Event()
    errors = []
    echo = EchoCanceller()
    try:
        net = threading.Thread(target=network, args=(settings, incoming, output, stop, online,
                                                     speech, errors, farewell_due))
        player = threading.Thread(target=play_live, args=(audio, echo, output, stop, speech, errors))
        try:
            net.start()
            while not online.wait(0.1):
                if stop.is_set():
                    if errors:
                        raise errors[0]
                    return
            player.start()
            play_ack(audio, ack)
            mic.clear()
            print(f"[LIVE] {MODEL}. Микрофон в эфире. Для выхода: «{END_PHRASE}».")
            packet = bytearray()
            frames = peak = 0
            next_report = time.monotonic() + 8
            last_input = time.monotonic()
            last_speech = last_input
            while not stop.is_set():
                block = mic.read()
                now = time.monotonic()
                if speech.is_set():
                    speech.clear()
                    last_speech = now
                elif now - last_speech >= SILENCE_SECONDS:
                    print(f"[STOP] {SILENCE_SECONDS} секунд без речи. Завершаю диалог.")
                    farewell_due.set()
                    break
                if block is None:
                    if time.monotonic() - last_input > 12:
                        raise RuntimeError("12 секунд без сигнала USB, закрываю сеанс")
                    continue
                last_input = time.monotonic()
                clean = echo.clean(block)
                packet.extend(clean)
                if len(packet) >= 2560:
                    if online.is_set():
                        try:
                            incoming.put_nowait(bytes(packet))
                            frames += len(packet) // 640
                        except queue.Full:
                            pass  # Drop stale capture if the transport is stalled.
                    packet.clear()
                level = audioop.rms(clean, 2)
                peak = max(peak, level)
                if last_input >= next_report:
                    print(f"[MIC] В поток {frames * .02:.1f} с, пик после эхоподавления {peak}.")
                    frames = peak = 0
                    next_report = last_input + 8
        finally:
            stop.set()
            try:
                if player.ident is not None:
                    player.join()
                    audio.PlayStop(APP)
            finally:
                if net.ident is not None:
                    net.join()
    finally:
        echo.close()
    if errors:
        raise errors[0]
    if farewell_due.is_set():
        play_ack(audio, goodbye)
        print(f"[SPEAKER] {END_PHRASE.capitalize()}.", flush=True)


def main():
    settings = read_settings(ENV_FILE)
    for key in ("G1_PROXY_ADDR", "G1_PROXY_USER", "G1_PROXY_PASSWORD", "OPENAI_API_KEY"):
        if not settings.get(key):
            raise ValueError(f"Заполните {key} в {ENV_FILE}")
    ChannelFactoryInitialize(0, "eth0")
    audio = AudioClient()
    audio.SetTimeout(5)
    audio.Init()
    set_code = audio.SetVolume(100)
    code, volume = audio.GetVolume()
    if code != 0:
        raise RuntimeError(f"Аудиосервис G1 недоступен через eth0, код {code}")
    if isinstance(volume, dict):
        volume = volume.get("volume")
    if volume == 100:
        print("[READY] Громкость динамиков G1 — 100%.")
    else:
        print(f"[WARN] Громкость G1 после SetVolume(100): {volume}, код {set_code}.",
              file=sys.stderr)
    vosk.SetLogLevel(-1)
    model = vosk.Model(str(Path(os.environ.get("G1_VOSK_MODEL", VOSK_MODEL))))
    if model.vosk_model_find_word("кекс") < 0:
        raise ValueError("В словаре Vosk отсутствует «кекс»")
    ack = load_prompt_audio("ack.wav")
    goodbye = load_prompt_audio("goodbye.wav")
    with Microphone() as mic:
        initial = []
        while len(initial) < 30:
            frame = mic.read()
            if frame is not None:
                initial.append(audioop.rms(frame, 2))
        threshold = max(80, min(270, round(statistics.median(initial) * 2.5 + 35)))
        while True:
            mic.clear()
            wait_wake(model, mic, threshold)
            try:
                print("[WAKE] Кекс.")
                conversation(audio, ack, goodbye, settings, mic)
            except websocket.WebSocketBadStatusException as exc:
                print(f"[LIVE] HTTP {exc.status_code}", file=sys.stderr)
            except (RuntimeError, ValueError, OSError, websocket.WebSocketException) as exc:
                print(f"[ERROR] {exc}", file=sys.stderr)


def stop_assistant(signum, frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, stop_assistant)
    try:
        main()
    except KeyboardInterrupt:
        print("[STOP] Голос выключен.")
