"""Non-blocking ROS clients. All ROS operations run on the node's executor."""
import time
from collections import deque
from concurrent.futures import Future
from dataclasses import dataclass, field
from queue import Empty, Queue
from uuid import uuid4

from action_msgs.msg import GoalStatus
from rclpy.action import ActionClient

from g1_voice_dialog_interfaces.action import ExecuteRequest
from g1_voice_dialog_interfaces.msg import DialogNotice
from g1_voice_dialog_interfaces.srv import TrackingStatus


class Dialogue:
    """A session-scoped port for the voice worker, including across Live reconnects."""

    def __init__(self, node):
        self.id = uuid4().hex
        self.node = node
        self.closed = False
        self.notices = Queue(maxsize=32)
        self.seen = deque(maxlen=128)

    def request(self, name, args):
        response = Future()
        self.node.post(self.node.request, self, name, args, response)
        return response

    def notify(self, key, text):
        if self.closed or not text.strip() or key in self.seen or self.notices.full():
            return
        self.seen.append(key)
        self.notices.put_nowait(text.strip()[:1024])

    def next_notice(self):
        try:
            return self.notices.get_nowait()
        except Empty:
            return None

    def finish(self, reason, error=""):
        if not self.closed:
            self.closed = True
            self.node.post(self.node.finish, self, reason, error)


@dataclass(eq=False)
class Pending:
    session: Dialogue
    response: Future
    deadline: float
    greeting: bool = False
    goal: object = None
    query: object = None
    feedback_seen: set = field(default_factory=set)

    def deliver(self, status, **fields):
        if not self.response.done():
            self.response.set_result(dict(status=status, **fields))


class MainLogicClient:
    def __init__(self, node, action_timeout, query_timeout):
        self.node = node
        self.action_timeout = action_timeout
        self.query_timeout = query_timeout
        self.pending = set()
        self.actions = ActionClient(node, ExecuteRequest, "main_logic/execute")
        self.status = node.create_client(TrackingStatus, "main_logic/tracking_status")
        node.create_subscription(DialogNotice, "main_logic/dialog_notice", self._notice, 10)

    def _notice(self, msg):
        current = self.node.current
        if current and current.id == msg.session_id and msg.event_id:
            current.notify(msg.event_id, msg.text)

    def submit(self, session, name, args, response):
        query = name == "tracking_status"
        timeout = self.query_timeout if query else self.action_timeout
        call = Pending(session, response, time.monotonic() + timeout,
                       greeting=args.get("intent") == "greeting")
        self.pending.add(call)
        try:
            if query:
                if not self.status.service_is_ready():
                    return self._finish(call, "main_logic_unavailable")
                req = TrackingStatus.Request(session_id=session.id)
                call.query = self.status.call_async(req)
                call.query.add_done_callback(lambda future: self._status_done(call, future))
            else:
                if not self.actions.server_is_ready():
                    return self._finish(call, "main_logic_unavailable")
                goal = ExecuteRequest.Goal(
                    session_id=session.id, command=name,
                    intent=args.get("intent", ""), target_name=args.get("target_name") or "",
                )
                sent = self.actions.send_goal_async(
                    goal, feedback_callback=lambda msg: self._feedback(call, msg.feedback.text))
                sent.add_done_callback(lambda future: self._accepted(call, future))
        except Exception as exc:
            self._failure(call, exc)

    def _accepted(self, call, future):
        try:
            goal = future.result()
            if not goal.accepted:
                return self._finish(call, "rejected")
            if call not in self.pending or call.session.closed:
                goal.cancel_goal_async()
                return
            call.goal = goal
            goal.get_result_async().add_done_callback(lambda result: self._result(call, result))
            if call.greeting:
                # A greeting overlaps speech. The terminal result remains owned by MainLogic.
                call.deliver("dispatched")
        except Exception as exc:
            self._failure(call, exc)

    def _feedback(self, call, text):
        if call in self.pending and not call.greeting and text not in call.feedback_seen:
            call.feedback_seen.add(text)
            call.session.notify(uuid4().hex, text)

    def _result(self, call, future):
        if call not in self.pending:
            return
        try:
            reply = future.result()
            result = reply.result
            if reply.status != GoalStatus.STATUS_SUCCEEDED:
                status = "cancelled" if reply.status == GoalStatus.STATUS_CANCELED else "failed"
                self._finish(call, status, reason=result.reason or result.status)
                return
            self._finish(call, result.status or "unconfirmed", reason=result.reason,
                         settled=result.settled, turn_ready=result.turn_ready)
        except Exception as exc:
            self._failure(call, exc)

    def _status_done(self, call, future):
        if call not in self.pending:
            return
        try:
            result = future.result()
            self._finish(call, result.status or "unconfirmed", reason=result.reason,
                         visible=result.visible, turn_ready=result.turn_ready)
        except Exception as exc:
            self._failure(call, exc)

    def _finish(self, call, status, **details):
        self.pending.discard(call)
        call.deliver(status, **details)

    def _failure(self, call, exc):
        self.node.get_logger().warning("MainLogic: " + type(exc).__name__)
        self._finish(call, "main_logic_unavailable")

    def reap(self, closing=None):
        """Cancel only this dialogue's outstanding work, or an expired request."""
        now = time.monotonic()
        for call in list(self.pending):
            ended = call.session is closing or call.session.closed
            if not ended and now < call.deadline:
                continue
            self._finish(call, "cancelled" if ended else "main_logic_timeout")
            try:
                if call.goal is not None:
                    call.goal.cancel_goal_async()
                if call.query is not None:
                    self.status.remove_pending_request(call.query)
            except Exception as exc:
                self.node.get_logger().warning("MainLogic cancellation: " + type(exc).__name__)
