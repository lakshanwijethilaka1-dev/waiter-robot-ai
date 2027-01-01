"""Dual Motor Driver + 24/7 Wi-Fi ESP32 Command Executor for Raspberry Pi 4 & Pi 5.

Executes every motion/stop/action command decided by the Raspberry Pi Brain simultaneously on:
  1. The 24/7 Wi-Fi ESP32 Bridge Service (<1ms UDP port 4210 + persistent HTTP/1.1 Keep-Alive port 80)
  2. Local Raspberry Pi GPIO TB6612FNG / L298N pins (if wired directly; gracefully simulated otherwise)
"""

from __future__ import annotations

import logging
import threading
from typing import Callable, Dict, Optional

from config import TB6612Config
from hardware.esp32_bridge import ESP32BridgeService

logger = logging.getLogger("waiter_robot.motors")


class TB6612MotorDriver:
    """Controls robot motors continuously via Wi-Fi ESP32 Bridge and/or local Raspberry Pi GPIO."""

    def __init__(
        self,
        cfg: TB6612Config,
        on_esp32_sensor: Optional[Callable[[Dict[str, object]], None]] = None,
        on_esp32_ip_learned: Optional[Callable[[str], None]] = None,
    ) -> None:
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

        def _handle_ip_learned(new_ip: str) -> None:
            self.cfg.esp32_ip = new_ip
            if on_esp32_ip_learned:
                on_esp32_ip_learned(new_ip)

        self.esp32 = ESP32BridgeService(
            initial_ip=self.cfg.esp32_ip,
            udp_port=self.cfg.esp32_udp_port,
            http_port=getattr(self.cfg, "esp32_http_port", 80),
            on_sensor_callback=on_esp32_sensor,
            on_ip_learned=_handle_ip_learned,
        )

    @property
    def simulation_mode(self) -> bool:
        return self.simulated and not bool(self.esp32.esp32_ip or self.cfg.esp32_ip)

    def _init_gpio(self) -> None:
        try:
            from gpiozero import DigitalOutputDevice, PWMOutputDevice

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
            logger.warning("Local Pi GPIO unavailable (%s) — routing motor commands via Wi-Fi ESP32 Bridge.", exc)

    @staticmethod
    def _clamp(val: float, limit: float) -> float:
        return max(-limit, min(limit, val))

    def _apply_channel(self, speed: float, in1, in2, pwm) -> None:
        if self.simulated:
            return
        if abs(speed) < 1e-3:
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

    def set_esp32_ip(self, ip: str, mark_seen: bool = False) -> str:
        cleaned = self.esp32.set_esp32_ip(ip, mark_seen=mark_seen)
        self.cfg.esp32_ip = cleaned
        return cleaned

    def drive(self, left: float, right: float) -> None:
        """Set differential left and right motor speeds in range [-1.0, 1.0] and execute on ESP32."""
        with self._lock:
            if self.cfg.esp32_ip and self.cfg.esp32_ip != self.esp32.esp32_ip:
                self.esp32.set_esp32_ip(self.cfg.esp32_ip)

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

            if abs(l_cmd) < 1e-3 and abs(r_cmd) < 1e-3:
                self.esp32.send_stop(brake=False)
            else:
                self.esp32.send_drive(l_cmd, r_cmd)

            self.left_speed = round(l_cmd, 3)
            self.right_speed = round(r_cmd, 3)

    def forward(self, speed: float = 0.45) -> None:
        self.drive(abs(speed), abs(speed))

    def backward(self, speed: float = 0.40) -> None:
        self.drive(-abs(speed), -abs(speed))

    def turn_left(self, speed: float = 0.35) -> None:
        self.drive(-abs(speed), abs(speed))

    def turn_right(self, speed: float = 0.35) -> None:
        self.drive(abs(speed), -abs(speed))

    def brake(self) -> None:
        """Active short-brake + immediate triple-burst ESP32 Wi-Fi emergency stop."""
        with self._lock:
            if not self.simulated and self._ain1 is not None:
                self._ain1.on()
                self._ain2.on()
                self._pwma.value = 0.0
                self._bin1.on()
                self._bin2.on()
                self._pwmb.value = 0.0
            self.esp32.send_stop(brake=True)
            self.left_speed = 0.0
            self.right_speed = 0.0

    def stop(self) -> None:
        """Coast stop both motors + immediate ESP32 Wi-Fi stop."""
        with self._lock:
            self._apply_channel(0.0, self._ain1, self._ain2, self._pwma)
            self._apply_channel(0.0, self._bin1, self._bin2, self._pwmb)
            self.esp32.send_stop(brake=False)
            self.left_speed = 0.0
            self.right_speed = 0.0

    def standby(self) -> None:
        """Put local driver into standby + stop ESP32."""
        with self._lock:
            if not self.simulated and self._stby is not None:
                self._pwma.value = 0.0
                self._pwmb.value = 0.0
                self._stby.off()
            self.esp32.send_stop(brake=False)
            self.left_speed = 0.0
            self.right_speed = 0.0
            self.standby_enabled = True

    def status(self) -> Dict[str, object]:
        esp_st = self.esp32.status()
        has_esp = bool(esp_st.get("esp32_ip"))
        return {
            "driver": "ESP32-WiFi+GPIO" if (has_esp and not self.simulated) else ("ESP32-WiFi" if has_esp else "TB6612FNG"),
            "esp32_ip": esp_st.get("esp32_ip") or self.cfg.esp32_ip,
            "esp32_connected": bool(esp_st.get("connected")),
            "esp32": esp_st,
            "simulated": self.simulation_mode,
            "left_speed": self.left_speed,
            "right_speed": self.right_speed,
            "standby": self.standby_enabled,
        }

    def close(self) -> None:
        self.standby()
        self.esp32.close()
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
