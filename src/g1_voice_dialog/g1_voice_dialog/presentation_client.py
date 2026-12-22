"""Bridge ROS slide state into the single, existing voice worker."""
import json
import queue
import threading
import time

from rclpy.clock import Clock, ClockType
from rclpy.qos import DurabilityPolicy, QoSProfile
from std_msgs.msg import String

from .narration import Narration


class Run:
    """One uninterrupted show. Only the ROS executor changes revision and waiting."""
    def __init__(self):
        self.stop = threading.Event()
        self.pages = queue.SimpleQueue()
        self.revision = None
        self.waiting = True


class PresentationClient:
    def __init__(self, node):
        self.node = node
        self.run = None
        self.pending = threading.Event()
        self.last_seen = 0.0
        self.rejected = None
        self.reader = Narration()
        self.ack = node.create_publisher(String, "presentation/narrated", 10)
        qos = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        node.create_subscription(String, "presentation/status", self.status, qos)
        node.create_timer(0.25, self.check, clock=Clock(clock_type=ClockType.STEADY_TIME))

    def cancel(self):
        if self.run:
            self.run.stop.set()
            self.run = None
        self.pending.clear()

    def check(self):
        if self.run and time.monotonic() - self.last_seen > 4:
            self.node.get_logger().warning("Нет статуса презентации. Останавливаю озвучку.")
            self.cancel()

    def reject_busy(self):
        if self.run:
            self.fail(self.run)

    def fail(self, run):
        if run is self.run:
            self.rejected = run.revision
            self.ack.publish(String(data="!" + run.revision))
            self.cancel()

    def status(self, msg):
        try:
            page = json.loads(msg.data)
            if not isinstance(page, dict):
                return
            if page.get("preview") or page.get("state") != "running":
                self.cancel()
                return
            revision = page["revision"]
            if not isinstance(revision, str) or not revision or revision == self.rejected:
                return
            ready = page["ready"] is True
            if ready:
                content = page["content"]
                text = content.get("notes") or content.get("text") or content.get("title")
                if not isinstance(text, str) or not text.strip():
                    raise ValueError()
        except (ValueError, KeyError, TypeError, AttributeError):
            self.node.get_logger().warning("Некорректный статус презентации.")
            self.cancel()
            return
        self.last_seen = time.monotonic()
        if self.run and self.run.revision == revision:
            return  # Repeated heartbeat or an acknowledgement still in transit.
        if self.run and not self.run.waiting:
            self.cancel()  # Manual navigation interrupts buffered speech.
        if not ready:
            return
        if self.node.current is not None:
            self.rejected = revision
            self.ack.publish(String(data="!" + revision))
            return
        first_page = self.run is None
        if first_page:
            self.run = Run()
        self.run.revision = revision
        self.run.waiting = False
        self.run.pages.put((revision, page.get("cue", revision), text))
        if first_page:
            self.pending.set()

    def done(self, run, revision):
        if run is self.run and revision == run.revision and not run.waiting:
            run.waiting = True
            self.ack.publish(String(data=revision))

    def serve(self, settings, audio, shutdown):
        # Runs in the voice thread. An ordinary dialog cannot own the speaker here.
        self.pending.clear()
        run = self.run
        if run is None or shutdown.is_set():
            return
        try:
            self.reader.present(settings, audio, run.pages, run.stop,
                                lambda revision: self.node.post(self.done, run, revision))
        except Exception as exc:
            if not run.stop.is_set():
                print(f"[PRESENTATION] Озвучка прервана ({type(exc).__name__}).", flush=True)
                self.node.post(self.fail, run)
