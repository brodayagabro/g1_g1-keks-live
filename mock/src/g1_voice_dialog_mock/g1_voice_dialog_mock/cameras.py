"""Read the G1 colour streams. FFmpeg never writes frames to disk."""
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Camera:
    device: str
    encoding: str
    size: str
    warmup: int


# RealSense index 0 on the depth interface is NOT the colour sensor.
BY_PATH = "/dev/v4l/by-path/platform-3610000.xhci-usb-0:"
CAMERAS = {
    "front": Camera(BY_PATH + "2.3.3:1.0-video-index0", "mjpeg", "2592x1944", 4),
    "down": Camera(BY_PATH + "3:1.3-video-index0", "yuyv422", "1920x1080", 24),
}


def ensure_free(device):
    path = Path(device)
    if not path.is_char_device() or not path.resolve().name.startswith("video"):
        raise OSError(f"Нет видеоустройства {device}")
    # Include the metadata and depth endpoints of this same physical USB camera.
    devices = [path]
    if path.parent == Path("/dev/v4l/by-path"):
        devices = list(path.parent.glob(path.name.rsplit(":", 1)[0] + ":*"))
    result = subprocess.run(["fuser", *map(str, devices)], capture_output=True, timeout=3)
    if result.returncode == 0:
        raise OSError(f"Камера занята, пропускаю {device}")
    if result.returncode != 1 or result.stderr.strip():
        raise OSError(f"Не удалось проверить занятость {device}")


def camera_command(camera):
    command = [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-f", "video4linux2", "-input_format", camera.encoding,
        "-video_size", camera.size, "-framerate", "30", "-i", camera.device,
    ]
    if camera.encoding == "mjpeg":
        # Preserve the camera's native JPEG, including its original dimensions.
        command.extend(["-c:v", "copy"])
    else:
        # Encode only every tenth YUYV frame after auto exposure has settled.
        select = f"select='gte(n,{camera.warmup})*not(mod(n-{camera.warmup},10))'"
        command.extend(["-filter_threads", "1", "-vf", select, "-vsync", "0",
                        "-threads", "1", "-c:v", "mjpeg", "-q:v", "3"])
    return command + ["-flush_packets", "1", "-f", "mpjpeg", "pipe:1"]


def read_jpeg(pipe):
    """Use FFmpeg's multipart length. JPEG payloads may contain embedded thumbnails."""
    boundary = pipe.readline(128)
    if boundary == b"\r\n":
        boundary = pipe.readline(128)
    if not boundary:
        raise EOFError("Видеопоток закрылся")
    if boundary.strip() != b"--ffmpeg":
        raise ValueError("Неожиданная граница кадра")
    size = 0
    for _ in range(8):
        line = pipe.readline(256)
        if line == b"\r\n":
            break
        name, _, value = line.partition(b":")
        if name.lower() == b"content-length":
            size = int(value)
    else:
        raise ValueError("Повреждён заголовок JPEG")
    if not 0 < size <= 16 * 1024 * 1024:
        raise ValueError("Недопустимый размер JPEG")
    data = pipe.read(size)
    if len(data) != size or not data.startswith(b"\xff\xd8"):
        raise ValueError("Повреждён кадр JPEG")
    return data


class CameraStream:
    """Drain each source independently. The publisher can take a frame only once."""

    def __init__(self, camera, clock_ns):
        self.camera = camera
        self.clock_ns = clock_ns
        self.stopping = threading.Event()
        self.lock = threading.Lock()
        self.latest = None
        self.error = None
        self.process = None
        self.thread = None

    def start(self):
        ensure_free(self.camera.device)
        self.process = subprocess.Popen(camera_command(self.camera), stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE)
        self.thread = threading.Thread(target=self._read, name="cv-" + self.camera.encoding)
        self.thread.start()

    def _read(self):
        try:
            skip = self.camera.warmup if self.camera.encoding == "mjpeg" else 0
            with self.process.stdout as pipe:
                while not self.stopping.is_set():
                    data = read_jpeg(pipe)
                    if skip:
                        skip -= 1
                        continue
                    captured = self.clock_ns()
                    with self.lock:
                        self.latest = (captured, data)
        except (OSError, EOFError, ValueError) as exc:
            if not self.stopping.is_set():
                self.error = str(exc)
        finally:
            if not self.stopping.is_set():
                self._stop_process()

    def take(self):
        with self.lock:
            frame, self.latest = self.latest, None
        return frame

    def _stop_process(self):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()

    def close(self):
        self.stopping.set()
        self._stop_process()
        if self.thread is not None:
            self.thread.join()
