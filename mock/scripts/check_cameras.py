"""Manual G1 check. Open free colour devices briefly and report statistics only."""
import io
import os
import time
from functools import partial
from uuid import uuid4

import rclpy
from PIL import Image
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import CompressedImage

from g1_voice_dialog_mock.cameras import CAMERAS
from g1_voice_dialog_mock.mock_cv import MockCV


def check():
    # Keep this probe's ROS communication local and independent of running nodes.
    os.environ["ROS_LOCALHOST_ONLY"] = "1"
    rclpy.init(args=[])
    namespace = "/camera_check_" + uuid4().hex
    executor = SingleThreadedExecutor()
    receiver = Node("frame_probe", namespace=namespace)
    stats = {view: [] for view in CAMERAS}

    def observe(view, msg):
        stamp = msg.header.stamp.sec * 10**9 + msg.header.stamp.nanosec
        age = (receiver.get_clock().now().nanoseconds - stamp) / 1e6
        with Image.open(io.BytesIO(msg.data), formats=["JPEG"]) as image:
            image.load()
            size = f"{image.width}x{image.height}"
        stats[view].append((stamp, age, size))

    cv = None
    try:
        for view in CAMERAS:
            receiver.create_subscription(CompressedImage, f"cv/{view}/image_raw/compressed",
                                         partial(observe, view), qos_profile_sensor_data)
        executor.add_node(receiver)
        cv = MockCV(namespace=namespace)
        executor.add_node(cv)
        deadline = time.monotonic() + 10
        while cv.streams and time.monotonic() < deadline:
            executor.spin_once(timeout_sec=0.1)
            if cv.streams and all(len(stats[view]) >= 12 for view in cv.streams):
                break
    finally:
        executor.shutdown()
        if cv:
            cv.destroy_node()
        receiver.destroy_node()
        rclpy.try_shutdown()

    passed = True
    for view, records in stats.items():
        stamps = [r[0] for r in records]
        ok = (len(records) >= 6 and all(0 <= age < 1000 and size == CAMERAS[view].size
                                         for _, age, size in records)
              and all(b > a for a, b in zip(stamps, stamps[1:])))
        passed &= ok
        if not records:
            print(view, "no frames")
            continue
        elapsed = (stamps[-1] - stamps[0]) / 1e9
        fps = (len(records) - 1) / elapsed if elapsed > 0 else 0
        print(f"{view} {len(records)} JPEG, {records[-1][2]}, {fps:.2f} fps, "
              f"max age {max(r[1] for r in records):.1f} ms, valid={ok}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(check())
