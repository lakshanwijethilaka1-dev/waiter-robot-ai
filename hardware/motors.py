"""TB6612FNG Dual H-Bridge Motor Driver controller for Raspberry Pi 4 & Pi 5.

Uses gpiozero (compatible with lgpio on Raspberry Pi 5 and modern 64-bit kernels
as well as Raspberry Pi 4). Automatically falls back to simulation mode when
GPIO hardware is unavailable so code can be tested safely off-robot.
"""

from __future__ import annotations

import logging
import threading
from typing import Dict

from config import TB6612Config

logger = logging.getLogger("waiter_robot.motors")


class TB6612MotorDriver:
    """Controls two DC geared motors via a TB6612FNG driver board."""

    def __init__(self, cfg: TB6612Config) -> None:
        self.cfg = cfg
        self._lock = threading.Lock()
        self.simulated = False
        self.left_speed = 0.0
        self.right_speed = 0.0
        self.standby_enabled = True

        self._pwma = None
        self._ain1 = None
        self._ain2 = None
        self._pwmb = None
        self._bin1 = None
        self._bin2 = None
        self._stby = None

        self._init_gpio()

    def _init_gpio(self) -> None:
        try:
            from gpiozero import DigitalOutputDevice, PWMOutputDevice

            # Detect whether real Raspberry Pi GPIO pin factory is usable
            self._stby = DigitalOutputDevice(self.cfg.stby, initial_value=False)
            self._ain1 = DigitalOutputDevice(self.cfg.ain1, initial_value=False)
            self._ain2 = DigitalOutputDevice(self.cfg.ain2, initial_value=False)
            self._pwma = PWMOutputDevice(self.cfg.pwma, frequency=1000, initial_value=0.0)

            self._bin1 = DigitalOutputDevice(self.cfg.bin1, initial_value=False)
            self._bin2 = DigitalOutputDevice(self.cfg.bin2, initial_value=False)
            self._pwmb = PWMOutputDevice(self.cfg.pwmb, frequency=1000, initial_value=0.0)

            self._stby.on()
            self.standby_enabled = False
            logger.info(
                "TB6612FNG GPIO initialized (PWMA=%d, AIN1=%d, AIN2=%d, PWMB=%d, BIN1=%d, BIN2=%d, STBY=%d)",
                self.cfg.pwma,
                self.cfg.ain1,
                self.cfg.ain2,
                self.cfg.pwmb,
                self.cfg.bin1,
                self.cfg.bin2,
                self.cfg.stby,
            )
        except Exception as exc:
            self.simulated = True
            self.standby_enabled = False
            logger.warning("GPIO unavailable (%s) — running TB6612FNG in simulation mode.", exc)

    @staticmethod
    def _clamp(val: float, limit: float) -> float:
        return max(-limit, min(limit, val))

    def _apply_channel(
        self,
        speed: float,
        in1,
        in2,
        pwm,
    ) -> None:
        if self.simulated:
            return
        if abs(speed) < 1e-3:
            # Coast stop
            in1.off()
            in2.off()
            pwm.value = 0.0
        elif speed > 0:
            in1.on()
            in2.off()
            pwm.value = min(1.0, abs(speed))
        else:
            in1.off()
            in2.on()
            pwm.value = min(1.0, abs(speed))

    def drive(self, left: float, right: float) -> None:
        """Set differential left and right motor speeds in range [-1.0, 1.0]."""
        with self._lock:
            max_spd = max(0.1, min(1.0, self.cfg.max_speed))
            l_cmd = self._clamp(left * self.cfg.left_trim, max_spd)
            r_cmd = self._clamp(right * self.cfg.right_trim, max_spd)

            if self.cfg.invert_left:
                l_cmd = -l_cmd
            if self.cfg.invert_right:
                r_cmd = -r_cmd

            if not self.simulated and self._stby is not None:
                self._stby.on()
            self.standby_enabled = False

            self._apply_channel(l_cmd, self._ain1, self._ain2, self._pwma)
            self._apply_channel(r_cmd, self._bin1, self._bin2, self._pwmb)
            self._mirror_esp32_udp(l_cmd, r_cmd)

            self.left_speed = round(l_cmd, 3)
            self.right_speed = round(r_cmd, 3)

    def _mirror_esp32_udp(self, l_cmd: float, r_cmd: float) -> None:
        raw_target = (self.cfg.esp32_ip or "").strip()
        if not raw_target:
            return
        try:
            import socket
            from urllib.parse import urlparse

            target_ip = urlparse(raw_target).hostname if raw_target.startswith("http") else raw_target
            if not target_ip:
                return

            mag = max(abs(l_cmd), abs(r_cmd))
            if mag < 1e-3:
                cmd_name = "stop"
                spd = 0
            else:
                spd = max(90, min(255, int(round(mag * 255))))
                if l_cmd > 0.05 and r_cmd > 0.05:
                    if l_cmd - r_cmd > 0.16:
                        cmd_name = "right"
                    elif r_cmd - l_cmd > 0.16:
                        cmd_name = "left"
                    else:
                        cmd_name = "forward"
                elif l_cmd < -0.05 and r_cmd < -0.05:
                    cmd_name = "backward"
                elif l_cmd < r_cmd:
                    cmd_name = "left"
                else:
                    cmd_name = "right"

            # Matches robot_siri_esp32.ino pollUdpFastLane() -> "<cmd>:<speed>" on UDP port 4210
            pkt = f"{cmd_name}:{spd}".encode("ascii")
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.sendto(pkt, (target_ip, self.cfg.esp32_udp_port))
        except Exception:
            pass

    def forward(self, speed: float = 0.45) -> None:
        self.drive(abs(speed), abs(speed))

    def backward(self, speed: float = 0.40) -> None:
        self.drive(-abs(speed), -abs(speed))

    def turn_left(self, speed: float = 0.35) -> None:
        self.drive(-abs(speed), abs(speed))

    def turn_right(self, speed: float = 0.35) -> None:
        self.drive(abs(speed), -abs(speed))

    def brake(self) -> None:
        """TB6612FNG active short-brake (IN1=HIGH, IN2=HIGH, PWM=0) + ESP32 UDP stop."""
        with self._lock:
            if not self.simulated and self._ain1 is not None:
                self._ain1.on()
                self._ain2.on()
                self._pwma.value = 0.0
                self._bin1.on()
                self._bin2.on()
                self._pwmb.value = 0.0
            self._mirror_esp32_udp(0.0, 0.0)
            self.left_speed = 0.0
            self.right_speed = 0.0

    def stop(self) -> None:
        """Coast stop both motors."""
        self.drive(0.0, 0.0)

    def standby(self) -> None:
        """Put TB6612FNG into low-power standby (STBY=LOW) + ESP32 UDP stop."""
        with self._lock:
            if not self.simulated and self._stby is not None:
                self._pwma.value = 0.0
                self._pwmb.value = 0.0
                self._stby.off()
            self._mirror_esp32_udp(0.0, 0.0)
            self.left_speed = 0.0
            self.right_speed = 0.0
            self.standby_enabled = True

    def status(self) -> Dict[str, object]:
        return {
            "driver": "TB6612FNG+ESP32" if self.cfg.esp32_ip else "TB6612FNG",
            "esp32_ip": self.cfg.esp32_ip,
            "simulated": self.simulated and not bool(self.cfg.esp32_ip),
            "left_speed": self.left_speed,
            "right_speed": self.right_speed,
            "standby": self.standby_enabled,
        }

    def close(self) -> None:
        self.standby()
        if not self.simulated:
            for dev in (
                self._pwma,
                self._ain1,
                self._ain2,
                self._pwmb,
                self._bin1,
                self._bin2,
                self._stby,
            ):
                if dev is not None:
                    try:
                        dev.close()
                    except Exception:
                        pass
