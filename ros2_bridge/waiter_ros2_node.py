"""Optional ROS 2 (Humble / Jazzy) Bridge Node for the Waiter Robot AI.

Bridges standard ROS 2 Nav2 topics to our TB6612FNG Motor Driver, HC-SR04 Ultrasonic
sensors, and Phone/Tablet IMU + Ordering Webhook server when ROS 2 (`rclpy`) is installed:
  - Subscribes `/cmd_vel` (`geometry_msgs/msg/Twist`) -> drives TB6612FNG left/right channels
  - Subscribes `/waiter/dispatch_table` (`std_msgs/msg/Int32`) -> dispatches via REST API
  - Publishes  `/ultrasonic/front` (`sensor_msgs/msg/Range`) at 10 Hz

Note: ROS 2 is NOT required for normal operation — `app.py` provides complete
autonomous ArUco + Phone-IMU + Ultrasonic obstacle-bypass navigation out of the box!
"""

from __future__ import annotations

import json
import math
import urllib.request

from config import RobotConfig
from hardware.motors import TB6612MotorDriver
from hardware.ultrasonic import UltrasonicMonitor


def run_ros2_node() -> None:
    try:
        import rclpy
        from geometry_msgs.msg import Twist
        from rclpy.node import Node
        from sensor_msgs.msg import Range
        from std_msgs.msg import Int32
    except ImportError as exc:
        raise SystemExit(
            "ROS 2 (rclpy) is not installed in this environment. "
            "Use `.venv/bin/python app.py` for standalone OpenCV + Phone-IMU navigation, "
            "or run this node inside a ROS 2 Jazzy/Humble environment."
        ) from exc

    class WaiterRobotROS2Bridge(Node):
        def __init__(self) -> None:
            super().__init__("waiter_robot_bridge")
            self.cfg = RobotConfig.load()
            self.motors = TB6612MotorDriver(self.cfg.tb6612)
            self.ultrasonic = UltrasonicMonitor(self.cfg.ultrasonic)
            self.wheel_base_m = 0.24

            self.create_subscription(Twist, "/cmd_vel", self._on_cmd_vel, 10)
            self.create_subscription(Int32, "/waiter/dispatch_table", self._on_dispatch, 10)
            self.range_pub = self.create_publisher(Range, "/ultrasonic/front", 10)
            self.create_timer(0.1, self._publish_range)
            self.get_logger().info("Waiter Robot ROS 2 Bridge started (/cmd_vel -> TB6612FNG).")

        def _on_cmd_vel(self, msg: Twist) -> None:
            v = float(msg.linear.x)
            w = float(msg.angular.z)
            left = v - (w * self.wheel_base_m / 2.0)
            right = v + (w * self.wheel_base_m / 2.0)
            self.motors.drive(left, right)

        def _on_dispatch(self, msg: Int32) -> None:
            table_id = int(msg.data)
            url = f"http://127.0.0.1:{self.cfg.http_port}/api/dispatch/{table_id}"
            req = urllib.request.Request(url, data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
            try:
                urllib.request.urlopen(req, timeout=2.0)
            except Exception as exc:
                self.get_logger().warning(f"Dispatch HTTP call failed: {exc}")

        def _publish_range(self) -> None:
            dist_m = self.ultrasonic.read_distance_cm() / 100.0
            msg = Range()
            msg.header.stamp = self.get_clock().now().to_msg()
            msg.header.frame_id = "ultrasonic_front_link"
            msg.radiation_type = Range.ULTRASOUND
            msg.field_of_view = math.radians(15.0)
            msg.min_range = 0.02
            msg.max_range = self.cfg.ultrasonic.max_distance_m
            msg.range = dist_m
            self.range_pub.publish(msg)

        def destroy_node(self) -> bool:
            self.motors.close()
            self.ultrasonic.close()
            return super().destroy_node()

    rclpy.init()
    node = WaiterRobotROS2Bridge()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == "__main__":
    run_ros2_node()
