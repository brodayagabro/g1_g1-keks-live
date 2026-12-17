"""The mock must skip occupied devices and never publish an old frame twice."""
import io
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from g1_voice_dialog_mock.cameras import (
    CAMERAS, CameraStream, camera_command, ensure_free, read_jpeg,
)


def part(jpeg):
    header = f"--ffmpeg\r\nContent-type: image/jpeg\r\nContent-length: {len(jpeg)}\r\n\r\n"
    return header.encode() + jpeg + b"\r\n"


def test_multipart_respects_payload_length():
    first = b"\xff\xd8inner thumbnail\xff\xd9more data\xff\xd9"
    second = b"\xff\xd8next\xff\xd9"
    stream = io.BytesIO(part(first) + part(second))
    assert read_jpeg(stream) == first
    assert read_jpeg(stream) == second
    with pytest.raises(EOFError):
        read_jpeg(stream)


@pytest.mark.parametrize("data", [
    b"invalid\r\n", b"--ffmpeg\r\nContent-Length: 16777217\r\n\r\n",
    part(b"wrong format"), part(b"\xff\xd8truncated\xff\xd9")[:-7],
])
def test_bad_stream(data):
    with pytest.raises(ValueError):
        read_jpeg(io.BytesIO(data))


def test_device_missing(tmp_path):
    with patch("subprocess.Popen") as popen, pytest.raises(OSError):
        ensure_free(str(tmp_path / "missing"))
    popen.assert_not_called()


@pytest.mark.parametrize("rc, message", [(0, b""), (1, b"cannot stat"), (2, b"")])
def test_skip_on_busy_device_or_probe_failure(rc, message):
    # A busy metadata device must also protect the colour device.
    camera = CAMERAS["front"]
    colour = Path(camera.device)
    metadata = colour.with_name(colour.name.replace("index0", "index1"))
    result = subprocess.CompletedProcess("fuser", rc, stdout=b"", stderr=message)
    stream = CameraStream(camera, lambda: 0)
    with patch.object(Path, "is_char_device", return_value=True), \
            patch.object(Path, "resolve", return_value=Path("/dev/video8")), \
            patch.object(Path, "glob", return_value=[colour, metadata]), \
            patch("subprocess.run", return_value=result) as probe, \
            patch("subprocess.Popen") as popen, pytest.raises(OSError):
        stream.start()
    assert probe.call_args.args[0] == ["fuser", str(colour), str(metadata)]
    popen.assert_not_called()
    stream.close()


def test_only_newest_frame_is_consumed_once():
    stream = CameraStream(CAMERAS["front"], lambda: 123)
    stream.latest = (123, b"new")
    assert stream.take() == (123, b"new")
    assert stream.take() is None


def test_read_only_video_paths_no_audio_or_file_output():
    for camera in CAMERAS.values():
        command = camera_command(camera)
        assert command.count("-i") == 1
        assert command[command.index("-i") + 1] == camera.device
        assert command[-3:] == ["-f", "mpjpeg", "pipe:1"]
        assert "video4linux2" in command
        assert camera.size in command
        assert "alsa" not in command
