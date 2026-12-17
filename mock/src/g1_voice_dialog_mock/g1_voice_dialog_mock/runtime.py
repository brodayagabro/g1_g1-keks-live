"""Shared launch defaults for the two test nodes."""
import signal

import rclpy
from rcl_interfaces.msg import ParameterDescriptor
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from rclpy.signals import SignalHandlerOptions


class TestPeer(Node):
    def __init__(self, name, **kwargs):
        kwargs.setdefault("namespace", "/keks_test")
        super().__init__(name, **kwargs)
        if self.get_namespace() == "/":
            super().destroy_node()
            raise ValueError("Для тестового пакета нужно отдельное пространство имён ROS")

    def setting(self, name, value, description):
        descriptor = ParameterDescriptor(read_only=True, description=description)
        return self.declare_parameter(name, value, descriptor).value


def run(node_type, args):
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    rclpy.init(args=args, signal_handler_options=SignalHandlerOptions.NO)
    executor = SingleThreadedExecutor()
    node = None
    try:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, stop)
        node = node_type()
        executor.add_node(node)
        while not stopping and rclpy.ok():
            executor.spin_once(timeout_sec=0.1)
    finally:
        executor.shutdown()
        if node is not None:
            node.destroy_node()
        rclpy.try_shutdown()
