"""One supervised ALSA capture shared by wake detection and the live session."""
import audioop
import os
import queue
import select
import subprocess
import threading
from pathlib import Path


def jieli_card(asound=Path("/proc/asound")):
    """Find the receiver by USB ID even if ALSA changes the card number or name."""
    for usb_id in sorted(asound.glob("card[0-9]*/usbid")):
        try:
            if usb_id.read_text().strip() == "4c4a:4155":
                return usb_id.with_name("id").read_text().strip()
        except OSError:
            # A receiver can disappear between enumeration and opening the card.
            continue
    return None


class Microphone:
    def __init__(self):
        self.override = os.environ.get("G1_MIC") or None
        self.device = None
        self.frames = queue.Queue(maxsize=12)
        self.stop = threading.Event()
        self.error = None
        self.worker = threading.Thread(target=self._supervise, name="voice-mic")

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

    def _supervise(self):
        try:
            self._capture()
        except Exception as exc:
            self.error = exc

    def read(self):
        if self.error is not None:
            raise RuntimeError("Ошибка захвата микрофона") from self.error
        try:
            return self.frames.get(timeout=1)
        except queue.Empty:
            return None

    def _capture_command(self):
        receiver = jieli_card()
        self.device = self.override or receiver
        if not self.device:
            return None
        if ":" not in self.device:
            self.device = f"plughw:CARD={self.device},DEV=0"
        if not receiver or self.device not in (f"plughw:CARD={receiver},DEV=0", f"hw:CARD={receiver},DEV=0"):
            return ["arecord", "-q", "-D", self.device, "-t", "raw", "-f", "S16_LE",
                    "-c", "1", "-r", "48000", "--period-time=20000", "--buffer-time=100000"]

        # Use the same receiver settings as g1_keks_live, including after a USB reconnect.
        subprocess.run(["amixer", "-q", "-c", receiver, "--stdin"],
                       input=b"sset Mic 100% cap\nsset 'Auto Gain Control' off\n", check=False, timeout=3)
        filters = ("highpass=f=80,lowpass=f=6800,"
                   "alimiter=level_in=10:limit=0.85:attack=3:release=100:level=0")
        return ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "alsa",
                "-ar", "48000", "-ac", "1", "-probesize", "32", "-analyzeduration", "0",
                "-i", self.device, "-af", filters, "-acodec", "pcm_s16le", "-f", "s16le",
                "-flush_packets", "1", "pipe:1"]

    def _capture(self):
        waiting = False
        while not self.stop.is_set():
            command = self._capture_command()
            if command is None:
                if not waiting:
                    source_name = "Jieli (4c4a:4155)"
                    print(f"[MIC] Жду микрофон {source_name}.")
                waiting = True
                self.stop.wait(1)
                continue
            waiting = False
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
