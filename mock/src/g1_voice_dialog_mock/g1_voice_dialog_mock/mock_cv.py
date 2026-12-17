"""Publish the two G1 colour cameras, with no tracking, storage or audio."""
import subprocess
from dataclasses import replace

from rclpy.clock import Clock, ClockType
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from rclpy.time import Time
from sensor_msgs.msg import CompressedImage

from .cameras import CAMERAS, CameraStream
from .runtime import TestPeer, run


class MockCV(TestPeer):
    def __init__(self, *, stream_factory=CameraStream, **kwargs):
        super().__init__("mock_cv", **kwargs)
        qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.BEST_EFFORT,
                         durability=DurabilityPolicy.VOLATILE)
        self.streams = {}
        self.outputs = {}
        self.reported = set()
        for view, camera in CAMERAS.items():
            path = self.setting(f"{view}_device", camera.device, "V4L2 colour capture device")
            if not path:
                continue
            topic = f"cv/{view}/image_raw/compressed"
            self.outputs[view] = self.create_publisher(CompressedImage, topic, qos)
            self.streams[view] = stream_factory(replace(camera, device=path), self._now_ns)
        # Camera I/O and JPEG encoding stay outside the executor.
        self.create_timer(1 / 3, self._publish, clock=Clock(clock_type=ClockType.STEADY_TIME))
        for view, stream in list(self.streams.items()):
            try:
                stream.start()
            except (OSError, subprocess.SubprocessError) as exc:
                self._unavailable(view, str(exc))

    def _now_ns(self):
        return self.get_clock().now().nanoseconds

    def _unavailable(self, view, error):
        self.get_logger().warning(f"{view}: {error}")
        self.streams.pop(view).close()

    def _publish(self):
        for view, stream in list(self.streams.items()):
            if stream.error:
                self._unavailable(view, stream.error)
                continue
            frame = stream.take()
            if frame is None:
                continue
            stamp_ns, jpeg = frame
            msg = CompressedImage(format="jpeg", data=jpeg)
            msg.header.stamp = Time(nanoseconds=stamp_ns).to_msg()
            msg.header.frame_id = f"{view}_color_optical_frame"
            self.outputs[view].publish(msg)
            if view not in self.reported:
                self.reported.add(view)
                self.get_logger().info(f"{view}: первый JPEG, {len(jpeg)} байт")

    def destroy_node(self):
        for stream in self.streams.values():
            stream.close()
        self.streams.clear()
        return super().destroy_node()


def main(args=None):
    run(MockCV, args)


if __name__ == "__main__":
    main()
