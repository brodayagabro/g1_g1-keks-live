"""Last CV observations. Image work is done on demand, outside ROS and audio callbacks."""
import base64
import io
import time
from concurrent.futures import ThreadPoolExecutor

from PIL import Image


VIEWS = {"front": "Вперёд", "down": "Вниз"}


def scene_result(frames):
    """Keep both original resolutions, with a label immediately before each image."""
    sizes, parts = {}, []
    for view, label in VIEWS.items():
        data = frames.get(view)
        if not data:
            continue
        try:
            with Image.open(io.BytesIO(data), formats=["JPEG", "PNG"]) as frame:
                if frame.width * frame.height > 24_000_000:
                    continue
                frame.load()
                if frame.format == "PNG":
                    encoded = io.BytesIO()
                    frame.convert("RGB").save(encoded, format="JPEG", quality=95)
                    data = encoded.getvalue()
                sizes[view] = list(frame.size)
        except (OSError, ValueError, Image.DecompressionBombError):
            continue
        url = "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
        parts.extend([{"type": "input_text", "text": label},
                      {"type": "input_image", "detail": "high", "image_url": url}])

    missing = [view for view in VIEWS if view not in sizes]
    if not sizes:
        return {"status": "camera_unavailable", "missing": missing}
    return {"status": "partial" if missing else "ok", "views": list(sizes),
            "missing": missing, "sizes": sizes, "image_parts": parts}


class Scene:
    """One ROS executor owns the cache. Zero-stamped or stale frames cannot be dated."""

    def __init__(self, max_age_s):
        self.max_age_ns = int(max_age_s * 1e9)
        self.frames = {}
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cv-snapshot")
        self.job = None

    def update(self, view, msg, now_ns):
        stamp = msg.header.stamp.sec * 1_000_000_000 + msg.header.stamp.nanosec
        if not 0 < stamp <= now_ns or now_ns - stamp > self.max_age_ns:
            return
        previous = self.frames.get(view)
        if previous and stamp <= previous[0] <= now_ns:
            return
        self.frames[view] = (stamp, time.monotonic_ns(), msg)

    def inspect(self, response, now_ns):
        if self.job is not None and not self.job.done():
            response.set_result({"status": "camera_busy"})
            return
        received_ns = time.monotonic_ns()
        snapshot = {
            view: msg.data for view, (stamp, received, msg) in self.frames.items()
            if 0 <= now_ns - stamp <= self.max_age_ns
            and received_ns - received <= self.max_age_ns
        }

        def prepare():
            if not response.set_running_or_notify_cancel():
                return
            try:
                response.set_result(scene_result(snapshot))
            except Exception:
                response.set_result({"status": "capture_failed"})

        self.job = self.pool.submit(prepare)

    def close(self):
        self.frames.clear()
        self.pool.shutdown(wait=True, cancel_futures=True)
