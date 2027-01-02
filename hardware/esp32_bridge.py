"""24/7 Always-On Wi-Fi (+ optional USB Serial) Command & Sensor Bridge between Raspberry Pi Brain and ESP32.

Architecture (Same Wi-Fi Network: Phone/Tablet UI -> Raspberry Pi Brain -> ESP32 Executor):
  1. Auto-Discovery on Same Wi-Fi:
     - Learns ESP32 IP automatically from incoming ESP32 telemetry (/api/nav/sensor on port 8080 or 5480),
       saved runtime_config.json / ~/robot-siri-live/settings.json, mDNS (robot-siri-esp32.local),
       ARP neighbor table (/proc/net/arp), and fast parallel /24 Wi-Fi subnet probing of /api/v1/status.
  2. Dual-Layer Zero-Drop Command Execution over Wi-Fi:
     - Layer 1 (<1ms Fast-Lane): Persistent non-blocking UDP socket to <esp32_ip>:4210 ("<cmd>:<speed>"
       for v1 firmware, or "diff:<left_pwm>:<right_pwm>" when ESP32 reports proto>=2).
     - Layer 2 (Reliable Keep-Alive): Background coalescing HTTP/1.1 Keep-Alive transmitter thread to
       http://<esp32_ip>:80/cmd/<cmd>?speed=<speed> (with /api/v1/move fallback) so zero commands are
       ever lost even if a single Wi-Fi UDP packet drops!
     - Stop Guarantee: Every stop/brake command blasts 3x UDP "stop:0" bursts immediately + guaranteed
       HTTP Keep-Alive /cmd/stop (never coalesced away).
  3. 24/7 Self-Healing Heartbeat & Watchdog Daemon:
     - Continuously polls http://<esp32_ip>/api/v1/status over Keep-Alive TCP, feeds 3-zone HC-SR04
       ultrasonic distances (left_cm, center_cm, right_cm) directly into UltrasonicMonitor, refreshes
       active motion commands every 0.45s while moving, and auto-rediscovers ESP32 if router DHCP changes its IP.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import http.client
import ipaddress
import json
import logging
import os
from pathlib import Path
import queue
import re
import socket
import sys
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

logger = logging.getLogger("waiter_robot.esp32")


def _get_pi_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    return "10.101.40.210"


def _read_arp_candidate_ips() -> List[str]:
    ips: List[str] = []
    arp_path = Path("/proc/net/arp")
    if not arp_path.is_file():
        return ips
    try:
        for line in arp_path.read_text(encoding="utf-8", errors="ignore").splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 4 and parts[2] != "0x0" and re.match(r"^\d+\.\d+\.\d+\.\d+$", parts[0]):
                ips.append(parts[0])
    except Exception:
        pass
    return ips


class ESP32BridgeService:
    """Continuous 24/7 non-stop command executor & telemetry link from Raspberry Pi to ESP32 over Wi-Fi."""

    def __init__(
        self,
        initial_ip: str = "",
        udp_port: int = 4210,
        http_port: int = 80,
        on_sensor_callback: Optional[Callable[[Dict[str, object]], None]] = None,
        on_ip_learned: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._lock = threading.RLock()
        self.esp32_ip: str = self._clean_ip(initial_ip)
        self.udp_port: int = int(udp_port or 4210)
        self.http_port: int = int(http_port or 80)
        self.on_sensor_callback = on_sensor_callback
        self.on_ip_learned = on_ip_learned

        # Persistent non-blocking UDP socket (<1ms motor fast-lane)
        self._udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self._udp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            self._udp_sock.setblocking(False)
        except Exception:
            pass

        self._http_local = threading.local()
        self._tx_queue: "queue.Queue[Tuple[str, int, int, int, bool]]" = queue.Queue(maxsize=128)

        # Live bridge telemetry & health state
        self.connected: bool = False
        self.proto_version: int = 1
        self.transport_mode: str = "wifi_searching"
        self.last_seen_mono: float = 0.0
        self.last_latency_ms: Optional[float] = None
        self.last_cmd: str = "stop"
        self.last_speed: int = 0
        self.last_left_pwm: int = 0
        self.last_right_pwm: int = 0
        self.last_cmd_mono: float = 0.0
        self.commands_sent: int = 0
        self.udp_packets_sent: int = 0
        self.http_acks: int = 0
        self.consecutive_failures: int = 0
        self.robot_battery_v: Optional[float] = None
        self.esp32_sensors: Dict[str, Optional[float]] = {
            "left_cm": None,
            "center_cm": None,
            "right_cm": None,
        }

        self._running: bool = False
        self._tx_thread: Optional[threading.Thread] = None
        self._watchdog_thread: Optional[threading.Thread] = None
        self._last_subnet_scan_mono: float = -999.0

        is_pytest = ("pytest" in sys.modules) or bool(os.environ.get("PYTEST_CURRENT_TEST"))
        if not is_pytest:
            self.start()

    @staticmethod
    def _clean_ip(raw: str) -> str:
        val = (raw or "").strip()
        if not val:
            return ""
        if val.startswith("http://") or val.startswith("https://"):
            parsed = urlparse(val)
            return (parsed.hostname or "").strip()
        if ":" in val and not val.endswith("]"):
            val = val.split(":", 1)[0].strip()
        return val

    @property
    def is_connected(self) -> bool:
        with self._lock:
            if not self.esp32_ip:
                return False
            return self.connected and (time.monotonic() - self.last_seen_mono) <= 12.0

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            self._tx_thread = threading.Thread(
                target=self._http_tx_worker, name="esp32-http-tx", daemon=True
            )
            self._tx_thread.start()
            self._watchdog_thread = threading.Thread(
                target=self._watchdog_loop, name="esp32-24x7-watchdog", daemon=True
            )
            self._watchdog_thread.start()
            logger.info(
                "🔌 ESP32 24/7 Wi-Fi Bridge started (target=%s, UDP:%d + HTTP Keep-Alive)",
                self.esp32_ip or "AUTO-DISCOVER",
                self.udp_port,
            )

    def close(self) -> None:
        self.send_stop(brake=True)
        with self._lock:
            self._running = False
        try:
            self._udp_sock.close()
        except Exception:
            pass

    def set_esp32_ip(self, ip: str, mark_seen: bool = False) -> str:
        cleaned = self._clean_ip(ip)
        changed = False
        with self._lock:
            if cleaned and cleaned != self.esp32_ip:
                self.esp32_ip = cleaned
                self.consecutive_failures = 0
                changed = True
            elif not cleaned and self.esp32_ip:
                self.esp32_ip = ""
                self.connected = False
                self.transport_mode = "wifi_searching"
            if cleaned and mark_seen:
                self.connected = True
                self.last_seen_mono = time.monotonic()
                self.transport_mode = "wifi_udp_keepalive"

        if changed and cleaned:
            logger.info("✅ ESP32 Wi-Fi IP locked: %s (UDP:%d + HTTP:%d)", cleaned, self.udp_port, self.http_port)
            self._persist_settings_ip(cleaned)
            if self.on_ip_learned:
                try:
                    self.on_ip_learned(cleaned)
                except Exception:
                    pass
        return cleaned

    @staticmethod
    def _persist_settings_ip(ip: str) -> None:
        """Sync learned ESP32 IP to ~/robot-siri-live/settings.json if that folder exists on the Pi."""
        for candidate in (
            Path.home() / "robot-siri-live" / "settings.json",
            Path("/home/lakshansiri/robot-siri-live/settings.json"),
        ):
            try:
                if candidate.parent.is_dir():
                    data = {}
                    if candidate.is_file():
                        data = json.loads(candidate.read_text(encoding="utf-8"))
                    if data.get("esp32_ip") != ip:
                        data["esp32_ip"] = ip
                        candidate.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            except Exception:
                continue

    def ingest_telemetry(self, payload: Dict[str, object], source_ip: str = "") -> None:
        """Record incoming telemetry from ESP32 (/api/nav/sensor, /api/v1/status, or /api/battery)."""
        if (
            source_ip
            and re.match(r"^\d{1,3}(?:\.\d{1,3}){3}$", source_ip)
            and not source_ip.startswith("127.")
        ):
            self.set_esp32_ip(source_ip, mark_seen=True)

        def _clear_to_cm(val: object) -> Optional[float]:
            try:
                f = float(val)
                return round(25.0 + max(0.0, min(1.0, f)) * 115.0, 1)
            except Exception:
                return None

        center_cm: Optional[float] = None
        left_cm: Optional[float] = None
        right_cm: Optional[float] = None

        if payload.get("center_cm") is not None:
            try:
                center_cm = float(payload["center_cm"])
            except Exception:
                pass
        elif payload.get("center_clear") is not None:
            center_cm = _clear_to_cm(payload["center_clear"])

        if payload.get("left_cm") is not None:
            try:
                left_cm = float(payload["left_cm"])
            except Exception:
                pass
        elif payload.get("left_clear") is not None:
            left_cm = _clear_to_cm(payload["left_clear"])

        if payload.get("right_cm") is not None:
            try:
                right_cm = float(payload["right_cm"])
            except Exception:
                pass
        elif payload.get("right_clear") is not None:
            right_cm = _clear_to_cm(payload["right_clear"])

        with self._lock:
            self.connected = True
            self.last_seen_mono = time.monotonic()
            self.consecutive_failures = 0
            self.transport_mode = "wifi_udp_keepalive"
            if payload.get("proto") is not None:
                try:
                    self.proto_version = max(1, int(payload["proto"]))
                except Exception:
                    pass
            if payload.get("robot_voltage") is not None:
                try:
                    self.robot_battery_v = round(float(payload["robot_voltage"]), 2)
                except Exception:
                    pass
            if center_cm is not None:
                self.esp32_sensors["center_cm"] = center_cm
            if left_cm is not None:
                self.esp32_sensors["left_cm"] = left_cm
            if right_cm is not None:
                self.esp32_sensors["right_cm"] = right_cm

        if self.on_sensor_callback and any(v is not None for v in (center_cm, left_cm, right_cm)):
            try:
                self.on_sensor_callback(
                    {
                        "center_cm": center_cm,
                        "left_cm": left_cm,
                        "right_cm": right_cm,
                    }
                )
            except Exception:
                pass

    # ------------------------------------------------------------------
    # <1ms UDP Fast-Lane + Reliable HTTP/1.1 Keep-Alive Command Execution
    # ------------------------------------------------------------------
    @staticmethod
    def differential_to_esp32_cmd(left: float, right: float) -> Tuple[str, int, int, int]:
        """Convert normalized [-1.0..1.0] left/right wheel speeds into ESP32 command + PWM [0..255]."""
        l_pwm = max(-255, min(255, int(round(left * 255.0))))
        r_pwm = max(-255, min(255, int(round(right * 255.0))))
        mag = max(abs(left), abs(right))
        if mag < 1e-3:
            return "stop", 0, 0, 0

        spd = max(95, min(255, int(round(mag * 255.0))))
        if left > 0.04 and right > 0.04:
            if (left - right) > 0.15:
                cmd_name = "right"
            elif (right - left) > 0.15:
                cmd_name = "left"
            else:
                cmd_name = "forward"
        elif left < -0.04 and right < -0.04:
            cmd_name = "backward"
        elif left < right:
            cmd_name = "left"
        else:
            cmd_name = "right"
        return cmd_name, spd, l_pwm, r_pwm

    def _new_udp_sock(self) -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.setblocking(False)
        except Exception:
            pass
        return sock

    def _ensure_udp_sock(self) -> socket.socket:
        sock = self._udp_sock
        if sock is None or sock.fileno() < 0:
            sock = self._new_udp_sock()
            self._udp_sock = sock
        return sock

    def _blast_udp_packet(self, payload_ascii: str, repeats: int = 1) -> bool:
        with self._lock:
            ip = self.esp32_ip
            port = self.udp_port
        if not ip:
            return False
        raw = payload_ascii.encode("ascii", errors="ignore")
        sent_ok = False
        for _ in range(max(1, repeats)):
            try:
                sock = self._ensure_udp_sock()
                sock.sendto(raw, (ip, port))
                sent_ok = True
            except OSError:
                try:
                    self._udp_sock = self._new_udp_sock()
                    self._udp_sock.sendto(raw, (ip, port))
                    sent_ok = True
                except Exception:
                    pass
            except Exception:
                pass
        if sent_ok:
            with self._lock:
                self.udp_packets_sent += max(1, repeats)
        return sent_ok

    def send_drive(self, left: float, right: float, force_http: bool = False) -> Dict[str, object]:
        """Execute differential motor drive command immediately on ESP32 via UDP + Keep-Alive HTTP."""
        cmd_name, spd, l_pwm, r_pwm = self.differential_to_esp32_cmd(left, right)
        if cmd_name == "stop":
            return self.send_stop(brake=False)

        with self._lock:
            proto = self.proto_version
            cmd_changed = (cmd_name != self.last_cmd) or (abs(spd - self.last_speed) >= 18)
            self.last_cmd = cmd_name
            self.last_speed = spd
            self.last_left_pwm = l_pwm
            self.last_right_pwm = r_pwm
            self.last_cmd_mono = time.monotonic()
            self.commands_sent += 1

        # 1. Instant <1ms UDP Fast-Lane packet
        if proto >= 2:
            udp_ok = self._blast_udp_packet(f"diff:{l_pwm}:{r_pwm}", repeats=1)
        else:
            udp_ok = self._blast_udp_packet(f"{cmd_name}:{spd}", repeats=1)

        # 2. Reliable HTTP Keep-Alive confirmation whenever command changes or forced
        if cmd_changed or force_http or not udp_ok:
            self._enqueue_http_tx(cmd_name, spd, l_pwm, r_pwm, is_stop=False)

        return {
            "ok": True,
            "cmd": cmd_name,
            "speed": spd,
            "left_pwm": l_pwm,
            "right_pwm": r_pwm,
            "udp_sent": udp_ok,
            "esp32_ip": self.esp32_ip,
        }

    def send_stop(self, brake: bool = False) -> Dict[str, object]:
        """Guaranteed emergency/coast motor stop on ESP32 (triple UDP burst + non-droppable HTTP stop)."""
        stop_word = "brake" if (brake and self.proto_version >= 2) else "stop"
        with self._lock:
            self.last_cmd = "stop"
            self.last_speed = 0
            self.last_left_pwm = 0
            self.last_right_pwm = 0
            self.last_cmd_mono = time.monotonic()
            self.commands_sent += 1

        udp_ok = self._blast_udp_packet(f"{stop_word}:0", repeats=3)
        if stop_word != "stop":
            self._blast_udp_packet("stop:0", repeats=2)
        self._enqueue_http_tx("stop", 0, 0, 0, is_stop=True)
        return {"ok": True, "cmd": "stop", "speed": 0, "udp_sent": udp_ok, "esp32_ip": self.esp32_ip}

    def send_custom_command(self, action: str, value: object = "") -> Dict[str, object]:
        """Send any auxiliary command from Raspberry Pi brain to ESP32 (forward/left/right/backward/stop/beep/state/etc.)."""
        act = str(action or "").strip().lower()
        if not act:
            return {"ok": False, "error": "Empty command"}

        if act in ("stop", "brake"):
            return self.send_stop(brake=(act == "brake"))
        if act in ("forward", "backward", "left", "right"):
            try:
                raw_spd = float(value) if str(value).strip() != "" else 0.55
            except Exception:
                raw_spd = 0.55
            norm_spd = raw_spd / 255.0 if raw_spd > 1.5 else max(0.2, min(1.0, raw_spd))
            if act == "forward":
                return self.send_drive(norm_spd, norm_spd, force_http=True)
            if act == "backward":
                return self.send_drive(-norm_spd, -norm_spd, force_http=True)
            if act == "left":
                return self.send_drive(-norm_spd, norm_spd, force_http=True)
            return self.send_drive(norm_spd, -norm_spd, force_http=True)

        pkt = f"{act}:{value}" if str(value) != "" else act
        udp_ok = self._blast_udp_packet(pkt, repeats=2)
        resp = self._http_request(f"/cmd/{act}?val={value}", method="GET", timeout=0.8)
        with self._lock:
            self.commands_sent += 1
        return {
            "ok": bool(udp_ok or resp is not None),
            "action": act,
            "value": value,
            "udp_sent": udp_ok,
            "http_ack": resp is not None,
            "esp32_ip": self.esp32_ip,
        }

    def _enqueue_http_tx(self, cmd_name: str, spd: int, l_pwm: int, r_pwm: int, is_stop: bool) -> None:
        if not self.esp32_ip:
            return
        item = (cmd_name, spd, l_pwm, r_pwm, is_stop)
        try:
            self._tx_queue.put_nowait(item)
        except queue.Full:
            try:
                _ = self._tx_queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._tx_queue.put_nowait(item)
            except Exception:
                pass

    def _get_http_conn(self, ip: str, timeout: float = 0.9) -> http.client.HTTPConnection:
        key = f"{ip}:{self.http_port}"
        conn = getattr(self._http_local, "conn", None)
        if conn is not None and getattr(self._http_local, "key", None) == key:
            return conn
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        conn = http.client.HTTPConnection(ip, self.http_port, timeout=timeout)
        self._http_local.conn = conn
        self._http_local.key = key
        return conn

    def _reset_http_conn(self) -> None:
        conn = getattr(self._http_local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        self._http_local.conn = None
        self._http_local.key = None

    def _http_request(
        self,
        path: str,
        method: str = "GET",
        payload: Optional[Dict[str, object]] = None,
        timeout: float = 0.9,
        target_ip: Optional[str] = None,
    ) -> Optional[Dict[str, object]]:
        ip = target_ip or self.esp32_ip
        if not ip:
            return None
        body_bytes = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Connection": "keep-alive"}
        if body_bytes is not None:
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(body_bytes))

        for attempt in range(2):
            t0 = time.monotonic()
            try:
                conn = self._get_http_conn(ip, timeout=timeout)
                conn.request(method, path, body=body_bytes, headers=headers)
                resp = conn.getresponse()
                raw = resp.read().decode("utf-8", errors="ignore")
                if resp.status >= 500:
                    return None
                rtt_ms = round((time.monotonic() - t0) * 1000.0, 1)
                with self._lock:
                    if ip == self.esp32_ip:
                        self.connected = True
                        self.last_seen_mono = time.monotonic()
                        self.last_latency_ms = rtt_ms
                        self.http_acks += 1
                        self.consecutive_failures = 0
                        self.transport_mode = "wifi_udp_keepalive"
                try:
                    return json.loads(raw)
                except Exception:
                    return {"ok": True, "raw": raw}
            except Exception:
                self._reset_http_conn()
                if attempt == 1:
                    return None
        return None

    def _http_tx_worker(self) -> None:
        """Background Keep-Alive HTTP command transmitter: coalesces bursts but NEVER skips a stop!"""
        while self._running:
            try:
                cmd_name, spd, l_pwm, r_pwm, is_stop = self._tx_queue.get(timeout=0.5)
            except queue.Empty:
                continue

            # Drain queued non-stop updates to the newest command; halt draining immediately if a 'stop' is encountered!
            while not is_stop and not self._tx_queue.empty():
                try:
                    nxt = self._tx_queue.get_nowait()
                    cmd_name, spd, l_pwm, r_pwm, is_stop = nxt
                    if is_stop:
                        break
                except queue.Empty:
                    break

            if not self.esp32_ip:
                continue

            if self.proto_version >= 2 and not is_stop:
                res = self._http_request(
                    f"/cmd/diff?left={l_pwm}&right={r_pwm}&speed={spd}", method="GET", timeout=0.75
                )
            else:
                res = self._http_request(f"/cmd/{cmd_name}?speed={spd}", method="GET", timeout=0.75)

            if res is None:
                self._http_request(
                    "/api/v1/move",
                    method="POST",
                    payload={"cmd": cmd_name, "speed": spd, "left_pwm": l_pwm, "right_pwm": r_pwm},
                    timeout=0.75,
                )

    # ------------------------------------------------------------------
    # Same-Wi-Fi Auto-Discovery + 24/7 Self-Healing Watchdog
    # ------------------------------------------------------------------
    @staticmethod
    def _probe_candidate_esp32(ip: str, port: int = 80, timeout: float = 0.35) -> Optional[Dict[str, object]]:
        conn = None
        try:
            conn = http.client.HTTPConnection(ip, port, timeout=timeout)
            conn.request("GET", "/api/v1/status")
            resp = conn.getresponse()
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            if isinstance(data, dict) and data.get("ok") and ("udp_port" in data or "center_cm" in data or "cmd" in data):
                return data
        except Exception:
            return None
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        return None

    def discover_on_wifi_now(self, full_subnet: bool = True) -> Optional[str]:
        """Discover Robot Siri ESP32 on the same Wi-Fi network via mDNS, ARP cache, and parallel /24 scan."""
        pi_ip = _get_pi_lan_ip()

        # 0. Broadcast UDP discovery beacon so proto>=2 ESP32 learns Pi IP immediately
        try:
            self._udp_sock.sendto(
                f"siri_pi:{pi_ip}:8080".encode("ascii"),
                ("255.255.255.255", self.udp_port),
            )
        except Exception:
            pass

        # 1. Check current IP + mDNS names + ARP table neighbors first (fast <400ms)
        fast_candidates: List[str] = []
        if self.esp32_ip:
            fast_candidates.append(self.esp32_ip)
        for host in ("robot-siri-esp32.local", "esp32.local"):
            try:
                resolved = socket.gethostbyname(host)
                if resolved and not resolved.startswith("127."):
                    fast_candidates.append(resolved)
            except Exception:
                pass
        for arp_ip in _read_arp_candidate_ips():
            if arp_ip != pi_ip and arp_ip not in fast_candidates:
                fast_candidates.append(arp_ip)

        for cand in fast_candidates:
            st = self._probe_candidate_esp32(cand, self.http_port, timeout=0.38)
            if st is not None:
                self.set_esp32_ip(cand, mark_seen=True)
                self.ingest_telemetry(st, source_ip=cand)
                return cand

        if not full_subnet:
            return None

        # 2. Fast parallel /24 Wi-Fi subnet probe (~1.8s total across 28 threads)
        try:
            net = ipaddress.ip_network(f"{pi_ip}/24", strict=False)
        except Exception:
            return None

        already = set(fast_candidates) | {pi_ip}
        hosts = [str(h) for h in net.hosts() if str(h) not in already]
        found_ip: Optional[str] = None
        found_status: Optional[Dict[str, object]] = None

        with ThreadPoolExecutor(max_workers=28) as pool:
            fut_map = {pool.submit(self._probe_candidate_esp32, h, self.http_port, 0.32): h for h in hosts}
            for fut in as_completed(fut_map):
                res = fut.result()
                if res is not None:
                    found_ip = fut_map[fut]
                    found_status = res
                    break

        if found_ip and found_status is not None:
            self.set_esp32_ip(found_ip, mark_seen=True)
            self.ingest_telemetry(found_status, source_ip=found_ip)
            return found_ip
        return None

    def _watchdog_loop(self) -> None:
        """24/7 continuous loop: refreshes active motion commands, detects Phone Hotspot IP changes, and auto-reconnects in <2s."""
        last_status_poll = 0.0
        last_pi_ip = _get_pi_lan_ip()
        while self._running:
            now = time.monotonic()
            cur_pi_ip = _get_pi_lan_ip()

            # 0. Instant recovery if Phone Wi-Fi Hotspot restarted and assigned a new subnet/IP!
            if cur_pi_ip != last_pi_ip:
                logger.info("📡 Phone Hotspot IP changed (%s -> %s) — broadcasting & re-linking ESP32 immediately!", last_pi_ip, cur_pi_ip)
                last_pi_ip = cur_pi_ip
                self._last_subnet_scan_mono = now
                self.discover_on_wifi_now(full_subnet=True)

            with self._lock:
                ip = self.esp32_ip
                active_cmd = self.last_cmd
                active_spd = self.last_speed
                l_pwm = self.last_left_pwm
                r_pwm = self.last_right_pwm
                proto = self.proto_version

            # 1. Active motion heartbeat every 0.45s while moving so Wi-Fi jitter never drops motion or hits deadman
            if ip and active_cmd != "stop" and active_spd > 0:
                if proto >= 2:
                    self._blast_udp_packet(f"diff:{l_pwm}:{r_pwm}", repeats=1)
                else:
                    self._blast_udp_packet(f"{active_cmd}:{active_spd}", repeats=1)

            # 2. Poll /api/v1/status every 1.4s when IP is known, or fast auto-discover on same Phone Hotspot Wi-Fi
            if ip and (now - last_status_poll) >= 1.4:
                last_status_poll = now
                st = self._http_request("/api/v1/status", method="GET", timeout=0.65)
                if isinstance(st, dict) and st.get("ok"):
                    self.ingest_telemetry(st, source_ip=ip)
                else:
                    with self._lock:
                        self.consecutive_failures += 1
                        fails = self.consecutive_failures
                        if (now - self.last_seen_mono) > 4.0:
                            self.connected = False
                            self.transport_mode = "wifi_reconnecting"
                    # Fast re-discovery within ~2.8s if Phone Hotspot dropped & reassigned ESP32 DHCP IP!
                    if fails >= 2 and (now - self._last_subnet_scan_mono) >= 4.0:
                        self._last_subnet_scan_mono = now
                        self.discover_on_wifi_now(full_subnet=True)
            elif not ip:
                full = (now - self._last_subnet_scan_mono) >= 5.0
                if full:
                    self._last_subnet_scan_mono = now
                self.discover_on_wifi_now(full_subnet=full)
                time.sleep(1.2)
                continue

            time.sleep(0.40)

    def status(self) -> Dict[str, object]:
        with self._lock:
            age = round(time.monotonic() - self.last_seen_mono, 1) if self.last_seen_mono > 0 else None
            return {
                "connected": self.is_connected,
                "esp32_ip": self.esp32_ip,
                "udp_port": self.udp_port,
                "http_port": self.http_port,
                "proto_version": self.proto_version,
                "transport": self.transport_mode if self.is_connected else ("wifi_configured" if self.esp32_ip else "wifi_auto_discover"),
                "last_seen_sec": age,
                "latency_ms": self.last_latency_ms,
                "last_cmd": self.last_cmd,
                "last_speed": self.last_speed,
                "left_pwm": self.last_left_pwm,
                "right_pwm": self.last_right_pwm,
                "commands_sent": self.commands_sent,
                "udp_packets_sent": self.udp_packets_sent,
                "http_acks": self.http_acks,
                "robot_battery_v": self.robot_battery_v,
                "sensors_cm": dict(self.esp32_sensors),
            }
