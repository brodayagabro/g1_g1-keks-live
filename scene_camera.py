"""On-demand colour snapshots from the two cameras mounted on this G1."""
import base64
import io
import os
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass


@dataclass(frozen=True)
class Camera:
    label: str
    device: str
    input_format: str
    detail_size: str


CAMERAS = {
    # Both WebCamera units report the same serial number. Select the forward-facing USB port.
    "front": Camera("Вперёд", "/dev/v4l/by-path/platform-3610000.xhci-usb-0:2.3.2:1.0-video-index0",
                    "mjpeg", "2592x1944"),
    "down": Camera("Вниз", "/dev/v4l/by-id/usb-Intel_R__RealSense_TM__Depth_Camera_435i_"
                   "Intel_R__RealSense_TM__Depth_Camera_435i_253243061906-video-index0",
                   "yuyv422", "1920x1080"),
}
CAPTURE_SECONDS = 5


def open_camera(view, detail):
    camera = CAMERAS[view]
    device = os.environ.get("G1_CAMERA_" + view.upper()) or camera.device
    size = camera.detail_size if detail else "640x480"
    # The RealSense colour sensor needs about 0.8 s after opening for auto-exposure to settle.
    skip_frames = 24 if view == "down" else 4
    rate = ["-framerate", "30"] if view == "down" else []
    return subprocess.Popen(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "video4linux2",
         "-input_format", camera.input_format, "-video_size", size, *rate, "-i", device,
         "-filter_threads", "1", "-vf", rf"select=gte(n\,{skip_frames})", "-frames:v", "1",
         "-threads", "1", "-c:v", "mjpeg", "-q:v", "3", "-f", "image2pipe", "pipe:1"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )


def read_camera(process):
    try:
        jpeg, _ = process.communicate(timeout=CAPTURE_SECONDS)
        if process.returncode == 0:
            return jpeg
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
    return b""


def scene_result(requested, frames):
    from PIL import Image, ImageDraw, ImageFont

    images = {}
    for view in requested:
        if frames.get(view):
            try:
                with Image.open(io.BytesIO(frames[view])) as frame:
                    images[view] = frame.convert("RGB")
            except OSError:
                pass
    missing = [view for view in requested if view not in images]
    if not images:
        return {"status": "camera_unavailable", "missing": missing}

    if len(requested) == 1:
        # Preserve native resolution and the camera's JPEG for reading fine print.
        view = requested[0]
        size = list(images[view].size)
        jpeg = frames[view]
    else:
        height = min(480, *(im.height for im in images.values()))
        width = sum(round(im.width * height / im.height) for im in images.values())
        canvas = Image.new("RGB", (width, height + 40), (24, 27, 31))
        draw = ImageDraw.Draw(canvas)
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 24)
        left = 0
        for view, im in images.items():
            width = round(im.width * height / im.height)
            if im.size != (width, height):
                im = im.resize((width, height), Image.Resampling.LANCZOS
                               if hasattr(Image, "Resampling") else Image.LANCZOS)
            canvas.paste(im, (left, 40))
            draw.text((left + 12, 4), CAMERAS[view].label, font=font, fill="white")
            left += width
        out = io.BytesIO()
        canvas.save(out, format="JPEG", quality=86)
        jpeg = out.getvalue()
        size = list(canvas.size)

    return {"status": "partial" if missing else "ok", "views": list(images),
            "missing": missing, "size": size,
            "image_url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")}


class SceneCapture:
    """Own and reap the short-lived camera processes, including on socket shutdown."""

    def __init__(self, view):
        self.requested = list(CAMERAS) if view == "both" else [view]
        self.processes = {}
        self.result = None
        for key in self.requested:
            try:
                self.processes[key] = open_camera(key, detail=view != "both")
            except OSError as exc:
                print(f"[CAMERA] {key}: {type(exc).__name__}", flush=True)
        self.thread = threading.Thread(target=self._collect, name="g1-camera-snapshot")
        self.thread.start()

    def _collect(self):
        try:
            with ThreadPoolExecutor(max_workers=2) as readers:
                frames = dict(zip(self.processes, readers.map(read_camera, self.processes.values())))
            self.result = scene_result(self.requested, frames)
        except Exception as exc:
            print(f"[CAMERA] Ошибка подготовки снимка: {type(exc).__name__}", flush=True)
            self.result = {"status": "capture_failed", "missing": self.requested}

    def poll(self):
        return None if self.thread.is_alive() else self.result

    def close(self):
        for process in self.processes.values():
            if process.poll() is None:
                process.kill()
        self.thread.join()
