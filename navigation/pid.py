"""PID steering controller with integral anti-windup and derivative smoothing."""

from __future__ import annotations

import time
from typing import Optional


class PIDController:
    """Computes smooth angular steering correction from horizontal marker error."""

    def __init__(
        self,
        kp: float = 0.55,
        ki: float = 0.02,
        kd: float = 0.14,
        output_limit: float = 0.45,
        integral_limit: float = 0.5,
        deadband: float = 0.03,
    ) -> None:
        self.kp = kp
        self.ki = ki
        self.kd = kd
        self.output_limit = output_limit
        self.integral_limit = integral_limit
        self.deadband = deadband

        self._integral = 0.0
        self._prev_error: Optional[float] = None
        self._prev_derivative = 0.0
        self._prev_time: Optional[float] = None

    def reset(self) -> None:
        self._integral = 0.0
        self._prev_error = None
        self._prev_derivative = 0.0
        self._prev_time = None

    def update(self, error: float, now: Optional[float] = None) -> float:
        """Compute steering output for normalized horizontal error [-1.0, 1.0].

        Positive error means marker is to the right of image center.
        """
        t = time.monotonic() if now is None else now
        if abs(error) < self.deadband:
            error = 0.0

        if self._prev_time is None or self._prev_error is None:
            dt = 0.05
            derivative = 0.0
        else:
            dt = max(1e-3, min(0.5, t - self._prev_time))
            raw_deriv = (error - self._prev_error) / dt
            # Low-pass filter derivative term to prevent jitter
            derivative = 0.6 * raw_deriv + 0.4 * self._prev_derivative

        self._integral += error * dt
        self._integral = max(-self.integral_limit, min(self.integral_limit, self._integral))

        output = (self.kp * error) + (self.ki * self._integral) + (self.kd * derivative)
        output = max(-self.output_limit, min(self.output_limit, output))

        self._prev_error = error
        self._prev_derivative = derivative
        self._prev_time = t
        return output
