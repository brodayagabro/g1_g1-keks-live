"""Send the G1's built-in low wave once using the installed ROS 2 interface."""
import json
import time
import uuid

import rclpy
from unitree_api.msg import Request, Response


EXECUTE_ACTION = 7106
WAVE_UNDER_HEAD = 25


def wave_hand(node):
    request = Request()
    request.header.identity.id = uuid.uuid4().int & ((1 << 63) - 1)
    request.header.identity.api_id = EXECUTE_ACTION
    request.parameter = json.dumps({"data": WAVE_UNDER_HEAD})
    reply = []

    def receive(message):
        identity = message.header.identity
        if (identity.id == request.header.identity.id and identity.api_id == EXECUTE_ACTION):
            reply.append(message.header.status.code)

    sub = node.create_subscription(Response, "/api/arm/response", receive, 10)
    pub = node.create_publisher(Request, "/api/arm/request", 1)
    deadline = time.monotonic() + 3
    while not (pub.get_subscription_count() and node.count_publishers(sub.topic_name)):
        if time.monotonic() >= deadline:
            return {"status": "controller_unavailable"}
        rclpy.spin_once(node, timeout_sec=0.05)

    pub.publish(request)
    deadline = time.monotonic() + 3
    while not reply:
        if time.monotonic() >= deadline:
            # The request may already have reached the arm. Never retry a motion.
            return {"status": "unconfirmed"}
        rclpy.spin_once(node, timeout_sec=0.05)
    code = reply[0]
    return {"status": "accepted" if code == 0 else "rejected", "code": code}


if __name__ == "__main__":
    rclpy.init()
    node = rclpy.create_node("keks_wave_hand")
    try:
        print(json.dumps(wave_hand(node)), flush=True)
    finally:
        node.destroy_node()
        rclpy.shutdown()
