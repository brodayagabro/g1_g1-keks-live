"""One supervised ALSA capture shared by wake detection and the live session."""
import audioop
import os
import queue
import select
import subprocess
import threading


class Microphone:
    def __init__(self):
        card = os.environ.get("G1_MIC", "UC02")
        self.device = card if ":" in card else f"plughw:CARD={card},DEV=0"
        self.frames = queue.Queue(maxsize=12)
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self._capture, daemon=True)

    def __enter__(self):
        self.worker.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.worker.join(5)

    def clear(self):
        while True:
            try:
                self.frames.get_nowait()
            except queue.Empty:
                return

    def read(self):
        try:
            return self.frames.get(timeout=1)
        except queue.Empty:
            return None

    def _capture(self):
        command = ["arecord", "-q", "-D", self.device, "-t", "raw", "-f", "S16_LE",
                   "-c", "1", "-r", "48000", "--period-time=20000", "--buffer-time=100000"]
        while not self.stop.is_set():
            state = None
            pending = bytearray()
            with subprocess.Popen(command, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, bufsize=0) as source:
                try:
                    while not self.stop.is_set():
                        ready, _, _ = select.select([source.stdout], [], [], 1.5)
                        if not ready:
                            break
                        raw = os.read(source.stdout.fileno(), 8192)
                        if not raw:
                            break
                        pending.extend(raw)
                        while len(pending) >= 1920:
                            pcm, state = audioop.ratecv(pending[:1920], 2, 1, 48000, 16000, state)
                            del pending[:1920]
                            try:
                                self.frames.put_nowait(pcm)
                            except queue.Full:
                                try:
                                    self.frames.get_nowait()
                                except queue.Empty:
                                    pass
                                self.frames.put_nowait(pcm)
                finally:
                    source.terminate()
                    try:
                        source.wait(0.7)
                    except subprocess.TimeoutExpired:
                        source.kill()
                        source.wait()
            if not self.stop.is_set():
                print("[MIC] Нет новых данных от USB. Восстанавливаю захват.")
                self.stop.wait(0.4)
