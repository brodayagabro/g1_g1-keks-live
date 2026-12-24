"""One streaming dialogue per activation. The network thread owns the socket."""
import base64
import json
import os
import queue
import select
import threading
import time
from collections import deque
from pathlib import Path

import websocket

from .audio import APP, load_prompt_audio, open_speaker, play_ack, play_live
from .echo import EchoCanceller
from .microphone import Microphone
from .tools import LiveTools
from .transport import close_live, load_settings, open_live
from .wake import calibrate, wait_wake

VOSK_MODEL = Path.home() / "unitree_sdk2_python_custom/example/g1/high_level/vosk-ru"
SILENCE_SECONDS = 60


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
        tools.dispatch(ws, stop)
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
        if tools.event(event, last_event):
            continue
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


class Conversation:
    def __init__(self, session, settings, shutdown, question=None, presentation=None):
        self.session = session
        self.settings = settings
        self.shutdown = shutdown
        self.incoming = queue.Queue(maxsize=6)
        self.output = queue.Queue(maxsize=80)
        self.stop = threading.Event()
        self.online = threading.Event()
        self.speech = threading.Event()
        self.errors = []
        self.tools = LiveTools(session, question=question, presentation=presentation)

    def network(self):
        history = deque(maxlen=32)
        connected = False
        backoff = 1
        try:
            while not self.stop.is_set():
                ws = None
                try:
                    self.tools.refresh_slide()
                    ws = open_live(self.settings, history, self.stop, question=self.tools.question)
                    if self.stop.is_set():
                        return
                    connected = True
                    while not self.incoming.empty():
                        self.incoming.get_nowait()
                    backoff = 1
                    self.online.set()
                    exchange(ws, history, self.incoming, self.output, self.stop,
                             self.speech, self.tools)
                    return
                except websocket.WebSocketBadStatusException as exc:
                    if not connected or (exc.status_code not in (408, 425, 429)
                                         and not 500 <= exc.status_code < 600):
                        raise
                except (OSError, EOFError, websocket.WebSocketConnectionClosedException,
                        websocket.WebSocketTimeoutException, websocket.WebSocketProxyException,
                        websocket.WebSocketAddressException):
                    if not connected:
                        raise
                finally:
                    self.online.clear()
                    if ws is not None:
                        close_live(ws)
                if not self.stop.is_set():
                    self.tools.disconnect()
                    print("[NET] Восстанавливаю голосовую связь.")
                    self.stop.wait(backoff)
                    backoff = min(backoff * 2, 12)
        except Exception as exc:
            if not self.stop.is_set():
                self.errors.append(exc)
        finally:
            self.stop.set()

    def capture(self, mic, echo):
        packet = bytearray()
        last_input = last_speech = time.monotonic()
        while not self.stop.is_set() and not self.shutdown.is_set():
            block = mic.read()
            now = time.monotonic()
            if not self.online.is_set() or self.speech.is_set():
                self.speech.clear()
                last_speech = now
            elif now - last_speech >= SILENCE_SECONDS:
                return "silence"
            if block is None:
                if now - last_input > 12:
                    raise RuntimeError("12 секунд без сигнала USB")
                continue
            last_input = now
            packet.extend(echo.clean(block))
            if len(packet) >= 2560:
                if self.online.is_set():
                    try:
                        self.incoming.put_nowait(bytes(packet))
                    except queue.Full:
                        pass  # Do not let a slow connection block the next mic read.
                packet.clear()
        if self.shutdown.is_set():
            return "shutdown"
        return "end_dialog" if self.tools.ended_by_user or self.tools.resume_requested else "remote_closed"

    def run(self, audio, mic, ack):
        echo = EchoCanceller()
        net = threading.Thread(target=self.network, name="voice-live")
        player = threading.Thread(target=play_live, name="voice-speaker",
                                  args=(audio, echo, self.output, self.stop, self.speech, self.errors))
        reason = "remote_closed"
        try:
            net.start()
            while not self.stop.is_set() and not self.shutdown.is_set():
                if self.online.wait(0.1):
                    play_ack(audio, ack)
                    mic.clear()
                    player.start()
                    reason = self.capture(mic, echo)
                    break
            if self.shutdown.is_set():
                reason = "shutdown"
            if self.errors:
                raise self.errors[0]
            # MainLogic must be able to release its work before a potentially
            # slow WebSocket close handshake or playback of the farewell.
            self.session.finish(reason)
        finally:
            self.stop.set()
            try:
                if player.ident is not None:
                    player.join()
                    audio.PlayStop(APP)
            finally:
                if net.ident is not None:
                    net.join()
                echo.close()
        return reason


def serve(open_dialog, shutdown, settings, model, audio, mic, presentation=None):
    ack = load_prompt_audio("ack.wav")
    goodbye = load_prompt_audio("goodbye.wav")
    threshold = calibrate(mic, shutdown)
    while not shutdown.is_set():
        mic.clear()
        woke = wait_wake(model, mic, threshold, shutdown, presentation)
        if shutdown.is_set():
            break
        if not woke:
            if presentation is None:
                break
            if not presentation.serve(settings, audio, shutdown, mic, model, threshold, EchoCanceller):
                continue
        question = presentation.question() if presentation else None
        if shutdown.is_set():
            break
        session = open_dialog()
        try:
            dialog = Conversation(session, settings, shutdown, question, presentation)
            reason = dialog.run(audio, mic, ack)
            if not shutdown.is_set():
                if dialog.tools.resume_requested:
                    presentation.resume(dialog.tools.question)
                elif reason in ("silence", "end_dialog"):
                    play_ack(audio, goodbye)
        except Exception as exc:
            # API errors can include the server's response body. Never publish or log it.
            code = type(exc).__name__
            print(f"[ERROR] Диалог прерван ({code}).")
            session.finish("error", code)


def run_voice(open_dialog, shutdown, *, presentation=None):
    import vosk

    settings = load_settings()
    vosk.SetLogLevel(-1)
    model = vosk.Model(str(Path(os.getenv("G1_VOSK_MODEL", VOSK_MODEL)).expanduser()))
    if model.vosk_model_find_word("кекс") < 0:
        raise ValueError("В словаре Vosk отсутствует «кекс»")
    audio = open_speaker()
    with Microphone() as mic:
        serve(open_dialog, shutdown, settings, model, audio, mic, presentation)
