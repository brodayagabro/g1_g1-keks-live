"""PPTX screen and operator controls. All transitions run on the ROS executor."""
# Adapted from neurohumanoid_ROS (soarm101-ros2), see docs/LICENSE-soarm.txt.
import json
import math
import secrets
import select
import sys
import time
from pathlib import Path

import rclpy
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile
from std_msgs.msg import String
from std_srvs.srv import Trigger

from g1_voice_dialog_interfaces.srv import PresentationCommand
from .slides import Screen, render


class PresentationNode(Node):
    def __init__(self, **kwargs):
        super().__init__("presentation", **kwargs)
        path = Path(self.declare_parameter("deck", "").value).expanduser().resolve()
        host = self.declare_parameter("host", "127.0.0.1").value
        port = self.declare_parameter("port", 8091).value
        self.preview = self.declare_parameter("preview", False).value
        self.timeout = self.declare_parameter("slide_timeout_s", 300.0).value
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("slide_timeout_s must be positive")
        self.slides, self.frames = render(path)
        self.index = 0
        self.state = "idle"
        self.show_id = secrets.token_hex(8)
        self.sequence = 0
        self.keyboard = sys.stdin if sys.stdin and sys.stdin.isatty() else None
        qos = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.status = self.create_publisher(String, "~/status", qos)
        self.narrated_sub = self.create_subscription(String, "~/narrated", self.narrated, 10)
        self.create_service(PresentationCommand, "~/command", self.command)
        self.create_service(Trigger, "~/get_context", self.get_context)
        self.create_service(Trigger, "~/get_deck", self.get_deck)
        self.create_timer(0.15, self.tick)
        self.screen = Screen((host, port))
        self.refresh(new_slide=True)
        print(f"Экран http://{host}:{self.screen.server_port}/  "
              "S — запуск или продолжение, P — пауза, N/B — листать, номер — выбрать, Q — стоп. Enter.",
              flush=True)
        if self.preview:
            print("Предпросмотр без звука. Время показа рассчитывается по числу слов.", flush=True)

    def snapshot(self):
        return dict(state=self.state, slide=self.index + 1, total=len(self.slides),
                    show_id=self.show_id, sequence=self.sequence,
                    revision=self.revision, cue=self.cue, ready=self.ready,
                    preview=self.preview, content=self.slides[self.index])

    def publish_status(self):
        self.status.publish(String(data=json.dumps(self.snapshot(), ensure_ascii=False)))
        self.last_publish = time.monotonic()

    def refresh(self, *, new_slide=False):
        self.sequence += 1
        if new_slide:
            self.cue = secrets.token_hex(8)  # Kept across pause/resume, unlike revision.
        self.revision = secrets.token_hex(8)
        self.ready = False
        self.changed = time.monotonic()
        self.screen.frame = (self.revision, self.frames[self.index])
        self.publish_status()
        print(f"{self.state}   {self.index + 1}/{len(self.slides)}   "
              f"{self.slides[self.index]['title']}", flush=True)

    def pause(self, reason):
        self.get_logger().warning(reason)
        self.state = "paused"
        self.refresh()

    def advance(self):
        if self.index + 1 == len(self.slides):
            self.state = "finished"
        else:
            self.index += 1
        self.refresh(new_slide=True)

    def narrated(self, msg):
        if self.preview or not self.ready or self.state != "running":
            return
        if msg.data == "!" + self.revision:
            self.pause("Голос занят или озвучка прервана. Проверьте VoiceDialog и нажмите S.")
        elif msg.data == self.revision:
            self.advance()

    def tick(self):
        if self.keyboard and select.select([self.keyboard], [], [], 0)[0]:
            line = self.keyboard.readline()
            if not line:
                self.keyboard = None
            key = line.strip().lower()
            cmd = {"s": "resume" if self.state == "paused" else "start", "p": "pause",
                   "q": "stop", "b": "previous", "n": "next"}.get(key)
            if key.isdecimal():
                cmd = "goto " + key
            if cmd:
                reply = self.command(PresentationCommand.Request(command=cmd), PresentationCommand.Response())
                if not reply.success:
                    print(reply.message, flush=True)
        if self.state != "running":
            return
        now = time.monotonic()
        if now - self.last_publish > 1:
            self.publish_status()  # A dead presentation process must stop the speaker.
        if not self.screen.visible():
            if self.ready or now - self.changed > 10:
                self.pause("Экран недоступен. Откройте видимую вкладку и нажмите S.")
            return
        if not self.preview and not self.count_publishers(self.narrated_sub.topic_name):
            if self.ready or now - self.changed > 10:
                self.pause("Нет VoiceDialog с параметром enable_presentation:=true.")
            return
        if not self.ready:
            self.ready = True
            self.changed = now
            self.publish_status()
        if self.preview:
            slide = self.slides[self.index]
            words = (slide["notes"] or slide["text"]).split()
            if now - self.changed >= max(3.0, len(words) / 2.5):
                self.advance()
        elif now - self.changed > self.timeout:
            self.pause("Истекло время озвучки слайда.")

    def command(self, request, response):
        cmd = request.command.strip().lower()
        # A late voice command must never affect another pause, slide or show.
        if cmd.startswith(("resume ", "pause ")):
            cmd, revision = cmd.split(" ", 1)
            if revision != self.revision or self.preview:
                response.message = "Показ изменился"
                return response
        selection = cmd.startswith("select ")
        if selection:
            fields = cmd.split()
            if (self.preview or self.state not in ("paused", "finished")
                    or len(fields) != 3 or fields[1] != self.revision):
                response.message = "Показ изменился"
                return response
            cmd = "goto " + fields[2]
        new_slide = False
        if cmd == "start" and self.state != "running":
            self.show_id = secrets.token_hex(8)
            self.state, self.index, new_slide = "running", 0, True
        elif cmd == "stop":
            self.show_id = secrets.token_hex(8)
            self.state, self.index, new_slide = "idle", 0, True
        elif cmd == "pause" and self.state == "running":
            self.state = "paused"
        elif cmd == "resume" and self.state == "paused":
            self.state = "running"
        elif cmd in ("next", "previous") or cmd.startswith("goto "):
            if cmd.startswith("goto "):
                raw = cmd[5:].strip()
                number = int(raw) if raw.isdecimal() and len(raw) <= 6 else 0
            else:
                number = self.index + (2 if cmd == "next" else 0)
            if not 1 <= number <= len(self.slides):
                response.message = "Нет такого слайда"
                return response
            self.index, new_slide = number - 1, True
            if self.state != "running":
                self.state = "paused"
        else:
            response.message = "Недопустимая команда для текущего состояния"
            return response
        self.refresh(new_slide=new_slide)
        response.success = True
        response.message = json.dumps(self.snapshot(), ensure_ascii=False) if selection else "ok"
        return response

    def get_context(self, request, response):
        response.success = True
        response.message = json.dumps(self.snapshot(), ensure_ascii=False)
        return response

    def get_deck(self, request, response):
        if not self.preview and self.state in ("paused", "finished"):
            response.success = True
            response.message = json.dumps(dict(state=self.state, slide=self.index + 1,
                                               revision=self.revision, slides=self.slides,
                                               show_id=self.show_id, sequence=self.sequence),
                                          ensure_ascii=False)
        return response

    def destroy_node(self):
        self.screen.shutdown()
        self.screen.server_close()
        super().destroy_node()


def main(args=None):
    rclpy.init(args=args)
    node = None
    try:
        node = PresentationNode()
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        if node is not None:
            node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
