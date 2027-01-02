"""HC-SR04 Ultrasonic multi-sensor monitor (Front + optional Left/Right) with median filtering."""

from __future__ import annotations

from collections import deque
import logging
import statistics
from typing import Deque, Dict, Optional

from config import UltrasonicConfig

logger = logging.getLogger("waiter_robot.ultrasonic")


class UltrasonicMonitor:
    """Reads front and optional side obstacle distances in cm and recommends bypass direction."""

    def __init__(self, cfg: UltrasonicConfig) -> None:
        self.cfg = cfg
        self.simulated = False
        self._sensors: Dict[str, object] = {}
        self._samples: Dict[str, Deque[float]] = {
            "front": deque(maxlen=5),
            "left": deque(maxlen=5),
            "right": deque(maxlen=5),
        }
        self._sim_cm: Dict[str, float] = {
            "front": 180.0,
            "left": 180.0,
            "right": 180.0,
        }
        self._esp32_cm: Dict[str, Optional[float]] = {
            "front": None,
            "left": None,
            "right": None,
        }
        self._last_esp32_ts: float = 0.0
        self._init_sensors()

    def _try_attach(self, name: str, trig: Optional[int], echo: Optional[int]) -> None:
        if trig is None or echo is None:
            return
        from gpiozero import DistanceSensor

        self._sensors[name] = DistanceSensor(
            echo=echo,
            trigger=trig,
            max_distance=self.cfg.max_distance_m,
        )
        logger.info("HC-SR04 [%s] initialized (TRIG=%d, ECHO=%d)", name, trig, echo)

    def _init_sensors(self) -> None:
        try:
            self._try_attach("front", self.cfg.front_trig, self.cfg.front_echo)
            self._try_attach("left", self.cfg.left_trig, self.cfg.left_echo)
            self._try_attach("right", self.cfg.right_trig, self.cfg.right_echo)
            if "front" not in self._sensors:
                self.simulated = True
        except Exception as exc:
            self.simulated = True
            logger.warning(
                "Ultrasonic GPIO unavailable (%s) — running HC-SR04 in simulation mode.",
                exc,
            )

    def ingest_esp32_distances(
        self,
        center_cm: Optional[float] = None,
        left_cm: Optional[float] = None,
        right_cm: Optional[float] = None,
    ) -> None:
        """Ingest live 3-zone HC-SR04 distances from ESP32 over Wi-Fi (takes priority over empty Pi GPIO)."""
        import time

        updated = False
        for side, raw_val in (("front", center_cm), ("left", left_cm), ("right", right_cm)):
            if raw_val is not None:
                clamped = max(2.0, min(400.0, float(raw_val)))
                self._esp32_cm[side] = clamped
                self._sim_cm[side] = clamped
                # Immediate safety response: never delay close-range obstacle detection behind stale 180cm samples
                if clamped <= self.cfg.stop_distance_cm or not self._samples[side]:
                    self._samples[side].clear()
                self._samples[side].append(clamped)
                updated = True
        if updated:
            self._last_esp32_ts = time.monotonic()

    def set_simulated_distance(self, distance_cm: float, side: str = "front") -> None:
        """Allow UI or tests to simulate front/left/right obstacle distance in cm."""
        if side in self._sim_cm:
            self._sim_cm[side] = max(2.0, min(400.0, float(distance_cm)))

    def _read_channel_cm(self, side: str) -> Optional[float]:
        import time

        # Priority 1: Live Wi-Fi telemetry from ESP32 3-zone HC-SR04 sensors (fresh within 4.5s)
        esp_val = self._esp32_cm.get(side)
        if esp_val is not None and self._last_esp32_ts > 0 and (time.monotonic() - self._last_esp32_ts) <= 4.5:
            self._samples[side].append(float(esp_val))
            return round(float(statistics.median(self._samples[side])), 1)

        sensor = self._sensors.get(side)
        if self.simulated:
            if side != "front" and getattr(self.cfg, f"{side}_trig") is None and self._sim_cm[side] == 180.0:
                return None
            raw_cm = self._sim_cm[side]
        elif sensor is None:
            return None
        else:
            try:
                raw_cm = float(sensor.distance) * 100.0
            except Exception:
                raw_cm = self.cfg.max_distance_m * 100.0

        self._samples[side].append(raw_cm)
        return round(float(statistics.median(self._samples[side])), 1)

    def read_distance_cm(self) -> float:
        """Return median-filtered front obstacle distance in centimeters."""
        val = self._read_channel_cm("front")
        return val if val is not None else 180.0

    def evaluate_safety(
        self,
        visual_free_bias: float = 0.0,
        visual_clearance_cm: Optional[float] = None,
    ) -> Dict[str, object]:
        """Classify obstacle status into CLEAR, SLOW, or STOP fusing Ultrasonic + Camera Eyes."""
        us_cm = self.read_distance_cm()
        dist_cm = min(us_cm, float(visual_clearance_cm)) if visual_clearance_cm is not None else us_cm
        visual_triggered = bool(visual_clearance_cm is not None and float(visual_clearance_cm) < us_cm)
        left_cm = self._read_channel_cm("left")
        right_cm = self._read_channel_cm("right")

        if dist_cm <= self.cfg.stop_distance_cm:
            zone = "STOP"
            speed_factor = 0.0
        elif dist_cm <= self.cfg.slow_distance_cm:
            zone = "SLOW"
            span = max(1.0, self.cfg.slow_distance_cm - self.cfg.stop_distance_cm)
            speed_factor = round(
                max(0.3, (dist_cm - self.cfg.stop_distance_cm) / span), 2
            )
        else:
            zone = "CLEAR"
            speed_factor = 1.0

        # Choose freer side for obstacle bypass ("left" or "right")
        if left_cm is not None and right_cm is not None and abs(right_cm - left_cm) >= 8.0:
            preferred_bypass = "right" if right_cm >= left_cm else "left"
        else:
            preferred_bypass = "right" if visual_free_bias >= 0.0 else "left"

        return {
            "distance_cm": round(dist_cm, 1),
            "ultrasonic_cm": us_cm,
            "visual_clearance_cm": visual_clearance_cm,
            "visual_obstacle": visual_triggered and zone == "STOP",
            "left_cm": left_cm,
            "right_cm": right_cm,
            "zone": zone,
            "speed_factor": speed_factor,
            "preferred_bypass": preferred_bypass,
            "simulated": self.simulated,
        }

    def close(self) -> None:
        if not self.simulated:
            for sensor in self._sensors.values():
                try:
                    sensor.close()
                except Exception:
                    pass
