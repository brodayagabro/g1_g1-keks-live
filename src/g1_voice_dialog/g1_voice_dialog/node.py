"""One rclpy executor, one voice worker. Never wait for I/O in a ROS callback."""
import math
import signal
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from queue import Empty, SimpleQueue

import rclpy
from rcl_interfaces.msg import ParameterDescriptor
from rclpy.clock import Clock, ClockType
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from rclpy.signals import SignalHandlerOptions
from sensor_msgs.msg import CompressedImage

from g1_voice_dialog_interfaces.msg import DialogEvent

from .bridge import Dialogue, MainLogicClient
from .scene import Scene, VIEWS
from .voice import run_voice


class VoiceDialog(Node):
    def __init__(self, **kwargs):
        super().__init__("voice_dialog", **kwargs)
        self.current = None
        self.mailbox = SimpleQueue()
        self.wakeup = self.create_guard_condition(self.drain)
        self.events = self.create_publisher(DialogEvent, "voice_dialog/events", 10)
        self.presentation = None
        if self.declare_parameter("enable_presentation", False, ParameterDescriptor(read_only=True)).value:
            from .presentation_client import PresentationClient
            interactive = self.declare_parameter(
                "interactive_presentation", True, ParameterDescriptor(read_only=True)).value
            self.presentation = PresentationClient(self, interactive)
        max_age = self._seconds("image_max_age_s", 1.0, "Maximum age of a stamped CV frame in seconds")
        self.scene = Scene(max_age)
        qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.BEST_EFFORT,
                         durability=DurabilityPolicy.VOLATILE)
        for view in VIEWS:
            self.create_subscription(CompressedImage, f"cv/{view}/image_raw/compressed",
                                     partial(self._image, view), qos)
        action_timeout = self._seconds("action_timeout_s", 25.0, "MainLogic action deadline in seconds")
        query_timeout = self._seconds("status_timeout_s", 2.0, "Tracking status deadline in seconds")
        self.logic = MainLogicClient(self, action_timeout, query_timeout)
        self.create_timer(0.1, self.logic.reap, clock=Clock(clock_type=ClockType.STEADY_TIME))

    def _seconds(self, name, default, description):
        descriptor = ParameterDescriptor(read_only=True, description=description)
        seconds = self.declare_parameter(name, default, descriptor).value
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError(f"{name} must be a positive number")
        return seconds

    def _image(self, view, msg):
        self.scene.update(view, msg, self.get_clock().now().nanoseconds)

    def post(self, method, *args):
        self.mailbox.put((method, args))
        self.wakeup.trigger()

    def drain(self):
        while True:
            try:
                method, args = self.mailbox.get_nowait()
            except Empty:
                return
            method(*args)

    def open_dialog(self):
        session = Dialogue(self)
        self.post(self._begin, session)
        return session

    def _emit(self, session, event, reason=""):
        self.events.publish(DialogEvent(stamp=self.get_clock().now().to_msg(),
                                        session_id=session.id, event=event, reason=reason))

    def _begin(self, session):
        self.current = session
        if self.presentation:
            self.presentation.reject_busy()
        self._emit(session, DialogEvent.STARTED)

    def request(self, session, name, args, response):
        if session is not self.current or session.closed:
            response.set_result({"status": "cancelled"})
        elif name == "inspect_scene":
            self.scene.inspect(response, self.get_clock().now().nanoseconds)
        else:
            self.logic.submit(session, name, args, response)

    def finish(self, session, reason, error=""):
        if session is self.current:
            self.current = None
            self.logic.reap(closing=session)
            if error:
                self._emit(session, DialogEvent.ERROR, error)
            self._emit(session, DialogEvent.ENDED, reason)

    def close(self):
        self.drain()
        if self.current:
            self.finish(self.current, "shutdown")
        self.scene.close()
        self.logic.actions.destroy()


def spin(node, shutdown, worker=None):
    if worker is None:
        worker = partial(run_voice, presentation=node.presentation)
    executor = SingleThreadedExecutor(context=node.context)
    executor.add_node(node)
    try:
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="voice") as threads:
            voice = threads.submit(worker, node.open_dialog, shutdown)
            try:
                while not voice.done() and node.context.ok():
                    executor.spin_once(timeout_sec=0.1)
            finally:
                shutdown.set()
                if node.presentation:
                    node.presentation.cancel()
            voice.result()
    finally:
        node.close()
        executor.shutdown()


def main(args=None):
    # Keep ROS alive until ENDED and cancellation have been sent on Ctrl+C.
    shutdown = threading.Event()
    rclpy.init(args=args, signal_handler_options=SignalHandlerOptions.NO)
    node = None
    try:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, lambda *_: shutdown.set())
        node = VoiceDialog()
        spin(node, shutdown)
    finally:
        if node is not None:
            node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
