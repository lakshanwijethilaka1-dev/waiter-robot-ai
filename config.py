"""Central configuration for the Raspberry Pi Waiter Robot AI system.

Supports Raspberry Pi 4 and Raspberry Pi 5 with a TB6612FNG dual motor driver,
1-to-3 HC-SR04 ultrasonic sensors, OpenCV ArUco pose + visual free-space analysis,
automated QR Ordering Webhook/Queue, and Phone/Tablet Wi-Fi control.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
from typing import Dict, Optional


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
MARKERS_DIR = DATA_DIR / "markers"
CALIBRATION_FILE = DATA_DIR / "camera_calibration.npz"
RUNTIME_CONFIG_FILE = DATA_DIR / "runtime_config.json"
ORDERS_DB_FILE = DATA_DIR / "orders_history.json"
SSL_CERT_FILE = DATA_DIR / "cert.pem"
SSL_KEY_FILE = DATA_DIR / "key.pem"


def _opt_int_env(name: str) -> Optional[int]:
    val = os.getenv(name, "").strip()
    return int(val) if val.isdigit() else None


@dataclass
class TB6612Config:
    """BCM GPIO pin mapping for TB6612FNG dual H-bridge motor driver."""

    # Left motor (Channel A)
    pwma: int = int(os.getenv("ROBOT_PWMA", "12"))   # Hardware PWM0
    ain1: int = int(os.getenv("ROBOT_AIN1", "5"))
    ain2: int = int(os.getenv("ROBOT_AIN2", "6"))
    # Right motor (Channel B)
    pwmb: int = int(os.getenv("ROBOT_PWMB", "13"))   # Hardware PWM1
    bin1: int = int(os.getenv("ROBOT_BIN1", "20"))
    bin2: int = int(os.getenv("ROBOT_BIN2", "21"))
    # Standby pin (HIGH = enabled)
    stby: int = int(os.getenv("ROBOT_STBY", "16"))
    # Trim / polarity adjustments for chassis wiring
    invert_left: bool = os.getenv("ROBOT_INVERT_LEFT", "false").lower() == "true"
    invert_right: bool = os.getenv("ROBOT_INVERT_RIGHT", "false").lower() == "true"
    left_trim: float = float(os.getenv("ROBOT_LEFT_TRIM", "1.0"))
    right_trim: float = float(os.getenv("ROBOT_RIGHT_TRIM", "1.0"))
    max_speed: float = float(os.getenv("ROBOT_MAX_SPEED", "0.65"))


@dataclass
class UltrasonicConfig:
    """BCM GPIO pin mapping for Front + optional Left/Right HC-SR04 sensors."""

    front_trig: int = int(os.getenv("ROBOT_US_TRIG", "23"))
    front_echo: int = int(os.getenv("ROBOT_US_ECHO", "24"))
    # Optional left/right HC-SR04 sensors for multi-zone obstacle bypass (None = disabled)
    left_trig: Optional[int] = _opt_int_env("ROBOT_US_LEFT_TRIG")   # e.g. GPIO 17
    left_echo: Optional[int] = _opt_int_env("ROBOT_US_LEFT_ECHO")   # e.g. GPIO 27
    right_trig: Optional[int] = _opt_int_env("ROBOT_US_RIGHT_TRIG") # e.g. GPIO 22
    right_echo: Optional[int] = _opt_int_env("ROBOT_US_RIGHT_ECHO") # e.g. GPIO 25
    max_distance_m: float = 2.5
    stop_distance_cm: float = float(os.getenv("ROBOT_OBSTACLE_STOP_CM", "35.0"))
    slow_distance_cm: float = float(os.getenv("ROBOT_OBSTACLE_SLOW_CM", "65.0"))


@dataclass
class VisionConfig:
    """ArUco marker dictionary, physical marker size, and camera settings."""

    aruco_dict_name: str = "DICT_4X4_50"
    marker_size_cm: float = float(os.getenv("ROBOT_MARKER_SIZE_CM", "14.0"))
    camera_source: str = os.getenv("ROBOT_CAMERA_SOURCE", "phone_browser")
    frame_width: int = 640
    frame_height: int = 480


@dataclass
class NavigationConfig:
    """PID steering, obstacle bypass maneuver, and target arrival parameters."""

    kp: float = float(os.getenv("ROBOT_PID_KP", "0.55"))
    ki: float = float(os.getenv("ROBOT_PID_KI", "0.02"))
    kd: float = float(os.getenv("ROBOT_PID_KD", "0.14"))
    base_speed: float = float(os.getenv("ROBOT_BASE_SPEED", "0.45"))
    min_speed: float = float(os.getenv("ROBOT_MIN_SPEED", "0.22"))
    search_turn_speed: float = float(os.getenv("ROBOT_SEARCH_SPEED", "0.28"))
    target_stop_distance_cm: float = float(os.getenv("ROBOT_TARGET_STOP_CM", "45.0"))
    align_tolerance: float = 0.12
    marker_lost_grace_sec: float = 1.2
    search_timeout_sec: float = 25.0
    table_wait_timeout_sec: float = 60.0
    # Active obstacle avoidance ("smart_bypass" goes around persistent obstacles; "pause_only" waits)
    obstacle_mode: str = os.getenv("ROBOT_OBSTACLE_MODE", "smart_bypass")
    bypass_wait_sec: float = float(os.getenv("ROBOT_BYPASS_WAIT_SEC", "2.0"))
    bypass_turn_sec: float = float(os.getenv("ROBOT_BYPASS_TURN_SEC", "0.85"))
    bypass_forward_sec: float = float(os.getenv("ROBOT_BYPASS_FWD_SEC", "1.1"))


@dataclass
class RobotConfig:
    """Top-level configuration container with JSON persistence."""

    tb6612: TB6612Config = field(default_factory=TB6612Config)
    ultrasonic: UltrasonicConfig = field(default_factory=UltrasonicConfig)
    vision: VisionConfig = field(default_factory=VisionConfig)
    navigation: NavigationConfig = field(default_factory=NavigationConfig)
    webhook_secret: str = os.getenv("ROBOT_WEBHOOK_SECRET", "")
    auto_dispatch_ready_orders: bool = True
    destinations: Dict[int, Dict[str, str]] = field(
        default_factory=lambda: {
            0: {"name_si": "කුස්සිය", "name_en": "Kitchen (Home Base)", "role": "home"},
            1: {"name_si": "මේස අංක 1", "name_en": "Table 1", "role": "table"},
            2: {"name_si": "මේස අංක 2", "name_en": "Table 2", "role": "table"},
            3: {"name_si": "මේස අංක 3", "name_en": "Table 3", "role": "table"},
            4: {"name_si": "මේස අංක 4", "name_en": "Table 4", "role": "table"},
        }
    )
    host: str = os.getenv("ROBOT_HOST", "0.0.0.0")
    https_port: int = int(os.getenv("ROBOT_HTTPS_PORT", "8443"))
    http_port: int = int(os.getenv("ROBOT_HTTP_PORT", "8080"))

    def to_dict(self) -> dict:
        return asdict(self)

    def save(self, path: Path = RUNTIME_CONFIG_FILE) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")

    @classmethod
    def load(cls, path: Path = RUNTIME_CONFIG_FILE) -> "RobotConfig":
        cfg = cls()
        if not path.exists():
            return cfg
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if "tb6612" in raw:
                cfg.tb6612 = TB6612Config(**raw["tb6612"])
            if "ultrasonic" in raw:
                cfg.ultrasonic = UltrasonicConfig(**raw["ultrasonic"])
            if "vision" in raw:
                cfg.vision = VisionConfig(**raw["vision"])
            if "navigation" in raw:
                cfg.navigation = NavigationConfig(**raw["navigation"])
            if "auto_dispatch_ready_orders" in raw:
                cfg.auto_dispatch_ready_orders = bool(raw["auto_dispatch_ready_orders"])
        except Exception:
            pass
        return cfg
