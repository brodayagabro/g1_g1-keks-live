"""Simulate MainLogic requests without loading a detector or an actuator driver."""
import math
import time
from dataclasses import dataclass

from rclpy.action import ActionServer, CancelResponse, GoalResponse
from rclpy.clock import Clock, ClockType
from rclpy.task import Future

from g1_voice_dialog_interfaces.action import ExecuteRequest
from g1_voice_dialog_interfaces.msg import DialogEvent
from g1_voice_dialog_interfaces.srv import TrackingStatus

from .runtime import TestPeer, run


@dataclass
class Session:
    session_id: str
    # None means disabled. An empty string represents a request without a name.
    target: str | None = None

    def state(self):
        if self.target is None:
            return "stopped", "Имитация сопровождения выключена."
        return "tracking", "Включена имитация сопровождения. Распознавание и повороты выключены."


@dataclass
class Wave:
    session: Session
    handle: object
    deadline: float
    finished: Future


class MockMainLogic(TestPeer):
    """The executor owns all state. Awaiting a wave leaves services and cancellation live."""

    def __init__(self, **kwargs):
        super().__init__("mock_main_logic", **kwargs)
        self.duration = self.setting("wave_duration_s", 7.0, "Duration of the simulated gesture")
        if not math.isfinite(self.duration) or self.duration < 0:
            raise ValueError("wave_duration_s must be finite and non-negative")
        self.session = None
        self.wave = None
        self.create_subscription(DialogEvent, "voice_dialog/events", self.on_event, 10)
        self.create_service(TrackingStatus, "main_logic/tracking_status", self.status)
        self.server = ActionServer(
            self, ExecuteRequest, "main_logic/execute", self.execute,
            goal_callback=self.accept, cancel_callback=lambda _: CancelResponse.ACCEPT,
        )
        self.create_timer(0.05, self._tick, clock=Clock(clock_type=ClockType.STEADY_TIME))
        self.get_logger().info("Тестовый режим. Физические действия отключены.")

    def _active(self, session_id):
        return self.session is not None and self.session.session_id == session_id

    def on_event(self, event):
        if not event.session_id:
            return
        if event.event == DialogEvent.STARTED and not self._active(event.session_id):
            self.session = Session(event.session_id)
        elif event.event in (DialogEvent.ENDED, DialogEvent.ERROR) and self._active(event.session_id):
            self.session = None
        else:
            return
        self.get_logger().info(f"Диалог {event.session_id[:8]} · {event.event}")
        self._tick()

    def status(self, request, response):
        if self._active(request.session_id):
            response.status, response.reason = self.session.state()
        else:
            response.status, response.reason = "stopped", "Нет активного тестового диалога."
        # Never assert that the camera identified a person or that motors are ready.
        response.visible = response.turn_ready = False
        return response

    def accept(self, request):
        if not self._active(request.session_id):
            return GoalResponse.REJECT
        if request.command == request.WAVE_HAND:
            valid = (request.intent in ("greeting", "requested")
                     and not request.target_name and self.wave is None)
        elif request.command == request.START_TRACKING:
            valid = not request.intent
        elif request.command == request.STOP_TRACKING:
            valid = not request.intent and not request.target_name
        else:
            valid = False
        return GoalResponse.ACCEPT if valid else GoalResponse.REJECT

    def _tick(self):
        wave = self.wave
        if wave is None or wave.finished.done():
            return
        if (wave.session is not self.session or wave.handle.is_cancel_requested
                or time.monotonic() >= wave.deadline):
            wave.finished.set_result(None)

    async def execute(self, handle):
        request = handle.request
        session = self.session
        self.get_logger().info(f"Имитация · {request.command} {request.intent}".rstrip())
        if (self._active(request.session_id) and not handle.is_cancel_requested
                and request.command == request.WAVE_HAND):
            if self.wave is not None:
                handle.abort()
                return ExecuteRequest.Result(status="busy", reason="Идёт имитация взмаха.")
            self.wave = Wave(session, handle, time.monotonic() + self.duration, Future())
            try:
                await self.wave.finished
            finally:
                self.wave = None
        if handle.is_cancel_requested:
            handle.canceled()
            return ExecuteRequest.Result(status="cancelled", reason="Имитация отменена.")
        if session is None or session is not self.session or not self._active(request.session_id):
            handle.abort()
            return ExecuteRequest.Result(status="cancelled", reason="Диалог завершён.")

        if request.command == request.WAVE_HAND:
            status, reason = "simulated", "Взмах смоделирован, рука не двигалась."
        else:
            session.target = request.target_name if request.command == request.START_TRACKING else None
            status, reason = session.state()
        handle.succeed()
        self.get_logger().info(reason)
        return ExecuteRequest.Result(status=status, reason=reason, settled=False, turn_ready=False)

    def destroy_node(self):
        self.server.destroy()
        return super().destroy_node()


def main(args=None):
    run(MockMainLogic, args)


if __name__ == "__main__":
    main()
