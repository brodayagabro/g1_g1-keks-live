import base64
from concurrent.futures import Future
from io import BytesIO
from types import SimpleNamespace

from PIL import Image

from g1_voice_dialog.scene import Scene, scene_result


def jpeg(color, size=(32, 24), fmt="JPEG"):
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format=fmt)
    return buf.getvalue()


def test_original_resolutions_and_separate_labels():
    views = {"front": jpeg("red", (2592, 1944)), "down": jpeg("blue", (1920, 1080))}
    result = scene_result(views)
    assert result["status"] == "ok"
    assert result["sizes"] == {"front": [2592, 1944], "down": [1920, 1080]}
    parts = result["image_parts"]
    assert [parts[i]["text"] for i in (0, 2)] == ["Вперёд", "Вниз"]
    for i, data in zip((1, 3), views.values()):
        assert parts[i]["detail"] == "high"
        assert base64.b64decode(parts[i]["image_url"].split(",")[1]) == data


def test_damaged_and_missing_views():
    frame = jpeg("white", fmt="PNG")
    partial = scene_result({"front": b"broken", "down": frame})
    assert partial["status"] == "partial"
    assert partial["missing"] == ["front"]
    assert partial["image_parts"][1]["image_url"].startswith("data:image/jpeg;base64,")
    assert scene_result({})["status"] == "camera_unavailable"


def test_reject_stale_future_or_out_of_order(monkeypatch):
    scene = Scene(1)
    ticks = [1]
    monkeypatch.setattr("g1_voice_dialog.scene.time.monotonic_ns", lambda: ticks[0])

    def put(view, ns, data):
        sec, nanosec = divmod(ns, 10**9)
        stamp = SimpleNamespace(sec=sec, nanosec=nanosec)
        title = SimpleNamespace(stamp=stamp)
        scene.update(view, SimpleNamespace(header=title, data=data), 5_000_000_000)

    def inspect(ns):
        reply = Future()
        scene.inspect(reply, ns)
        if scene.job:
            scene.job.result(2)
        return reply.result(2)

    try:
        for ns in (0, 3_900_000_000, 6_000_000_000):
            put("front", ns, jpeg("white"))
        assert inspect(5_000_000_000)["status"] == "camera_unavailable"
        put("front", 4_900_000_000, jpeg("blue"))
        put("front", 4_800_000_000, b"stale")
        assert inspect(5_000_000_000)["views"] == ["front"]
        assert inspect(6_000_000_000)["status"] == "camera_unavailable"
        ticks[0] += 1_000_000_001
        assert inspect(5_000_000_000)["status"] == "camera_unavailable"
    finally:
        scene.close()
