"""Bridge ROS slide state into the single, existing voice worker."""
import json
import queue
import threading
import time

from rclpy.clock import Clock, ClockType
from rclpy.qos import DurabilityPolicy, QoSProfile
from std_msgs.msg import String
from std_srvs.srv import Trigger

from g1_voice_dialog_interfaces.srv import PresentationCommand
from .narration import Narration
from .questions import Question
from .wake import wait_wake


class Run:
    """One uninterrupted show. Only the ROS executor changes revision and waiting."""
    def __init__(self):
        self.stop = threading.Event()
        self.pages = queue.SimpleQueue()
        self.revision = None
        self.waiting = True


class Monitor:
    """Only this local reader consumes the microphone while the speaker is active."""
    def __init__(self, run, echo):
        self.run = run
        self.echo = echo
        self.guard_until = 0.0
        self.interrupted = False

    def listen(self, model, mic, threshold):
        try:
            if wait_wake(model, mic, threshold, self.run.stop, monitor=self):
                if not self.run.stop.is_set():
                    self.interrupted = True
                    self.run.stop.set()
        except Exception as exc:
            print(f"[PRESENTATION] Голосовая пауза недоступна ({type(exc).__name__}). Нажмите P.")


class PresentationClient:
    def __init__(self, node, interactive):
        self.node = node
        self.interactive = interactive
        self.latest = None
        if interactive:
            self.commands = node.create_client(PresentationCommand, "presentation/command")
            self.deck = node.create_client(Trigger, "presentation/get_deck")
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
            # Published snapshots are replaced atomically, never mutated in place.
            self.latest = page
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

    def _call(self, client, request):
        # Wait only in the voice thread. The executor remains free to handle DDS.
        try:
            if not client.service_is_ready():
                return None
            completed = threading.Event()
            pending = client.call_async(request)
            pending.add_done_callback(lambda _: completed.set())
            if completed.wait(1.5):
                reply = pending.result()
                return reply.message if reply.success else None
            client.remove_pending_request(pending)
        except Exception as exc:
            print(f"[PRESENTATION] Нет ответа экрана ({type(exc).__name__}).")
        return None

    def question(self):
        if not self.interactive:
            return None
        raw = self._call(self.deck, Trigger.Request())
        if raw:
            try:
                return Question.from_deck(raw)
            except (TypeError, ValueError, KeyError, IndexError):
                print("[PRESENTATION] Не удалось получить материалы. Обычный диалог.")
        return None

    def select(self, revision, number):
        # The network thread polls this future instead of blocking microphone traffic.
        if self.commands.service_is_ready():
            cmd = PresentationCommand.Request(command=f"select {revision} {number}")
            return self.commands.call_async(cmd)
        return None

    def resume(self, question):
        cmd = PresentationCommand.Request(command="resume " + question.revision)
        if not self._call(self.commands, cmd):
            print("[PRESENTATION] Пауза уже изменилась или экран недоступен. Проверьте показ.")

    def serve(self, settings, audio, shutdown, mic, model, threshold, echo_factory):
        # Runs in the voice thread. An ordinary dialog cannot own the speaker here.
        self.pending.clear()
        run = self.run
        if run is None or shutdown.is_set():
            return
        monitor = listener = None
        try:
            if self.interactive:
                monitor = Monitor(run, echo_factory())
                mic.clear()
                listener = threading.Thread(target=monitor.listen, args=(model, mic, threshold),
                                            name="presentation-wake")
                listener.start()
            self.reader.present(settings, audio, run.pages, run.stop,
                                lambda revision: self.node.post(self.done, run, revision), monitor)
        except Exception as exc:
            if not run.stop.is_set():
                print(f"[PRESENTATION] Озвучка прервана ({type(exc).__name__}).", flush=True)
                self.node.post(self.fail, run)
        finally:
            run.stop.set()
            if listener and listener.ident is not None:
                listener.join()
            if monitor:
                monitor.echo.close()
        if monitor and monitor.interrupted and not shutdown.is_set():
            cmd = PresentationCommand.Request(command="pause " + run.revision)
            if self._call(self.commands, cmd):
                print("[PRESENTATION] Пауза по слову «Кекс». Жду вопрос.")
                return True
            self.node.post(self.fail, run)
        return False
