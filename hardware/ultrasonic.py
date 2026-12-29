"""HC-SR04 Ultrasonic obstacle sensor monitor with median noise filtering."""

from __future__ import annotations

from collections import deque
import logging
import statistics
from typing import Deque, Dict, Optional

from config import UltrasonicConfig

logger = logging.getLogger("waiter_robot.ultrasonic")


class UltrasonicMonitor:
    """Reads front obstacle distance in cm and classifies safety zones."""

    def __init__(self, cfg: UltrasonicConfig) -> None:
        self.cfg = cfg
        self.simulated = False
        self._sensor = None
        self._samples: Deque[float] = deque(maxlen=5)
        self._simulated_distance_cm: float = 180.0
        self._init_sensor()

    def _init_sensor(self) -> None:
        try:
            from gpiozero import DistanceSensor

            self._sensor = DistanceSensor(
                echo=self.cfg.front_echo,
                trigger=self.cfg.front_trig,
                max_distance=self.cfg.max_distance_m,
            )
            logger.info(
                "HC-SR04 initialized (TRIG=%d, ECHO=%d)",
                self.cfg.front_trig,
                self.cfg.front_echo,
            )
        except Exception as exc:
            self.simulated = True
            logger.warning(
                "Ultrasonic GPIO unavailable (%s) — running HC-SR04 in simulation mode.",
                exc,
            )

    def set_simulated_distance(self, distance_cm: float) -> None:
        """Allow UI or unit tests to simulate an obstacle distance in cm."""
        self._simulated_distance_cm = max(2.0, min(400.0, float(distance_cm)))

    def read_distance_cm(self) -> float:
        """Return median-filtered obstacle distance in centimeters."""
        if self.simulated or self._sensor is None:
            raw_cm = self._simulated_distance_cm
        else:
            try:
                raw_cm = float(self._sensor.distance) * 100.0
            except Exception:
                raw_cm = self.cfg.max_distance_m * 100.0

        self._samples.append(raw_cm)
        return round(float(statistics.median(self._samples)), 1)

    def evaluate_safety(self) -> Dict[str, object]:
        """Classify obstacle status into CLEAR, SLOW, or STOP."""
        dist_cm = self.read_distance_cm()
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

        return {
            "distance_cm": dist_cm,
            "zone": zone,
            "speed_factor": speed_factor,
            "simulated": self.simulated,
        }

    def close(self) -> None:
        if not self.simulated and self._sensor is not None:
            try:
                self._sensor.close()
            except Exception:
                pass
