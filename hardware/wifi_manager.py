"""Raspberry Pi Phone-Hotspot Wi-Fi Fast-Connect & Live Status Manager.

Provides non-blocking status inspection, nearby hotspot scanning, instant reconnect,
and persistent NetworkManager + /etc/default/robot-wifi-hotspot configuration so
Raspberry Pi stays locked onto the Phone's Wi-Fi Hotspot 24/7 with <2s recovery.
"""

from __future__ import annotations

import logging
from pathlib import Path
import re
import shutil
import socket
import subprocess
from typing import Dict, List, Optional

logger = logging.getLogger("waiter_robot.wifi")

HOTSPOT_ENV_FILE = Path("/etc/default/robot-wifi-hotspot")


def _run_cmd(args: List[str], timeout: float = 6.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def get_wifi_status(iface: str = "wlan0") -> Dict[str, object]:
    """Return live Wi-Fi / Phone Hotspot connection telemetry for Admin dashboard."""
    ssid = ""
    signal_pct: Optional[int] = None
    ip_addr = ""
    gateway_ip = ""
    power_save = "unknown"
    watchdog_active = False
    configured_ssid = ""

    if HOTSPOT_ENV_FILE.is_file():
        try:
            for line in HOTSPOT_ENV_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("HOTSPOT_SSID="):
                    configured_ssid = line.split("=", 1)[1].strip().strip('"').strip("'")
        except Exception:
            pass

    if shutil.which("ip"):
        try:
            r_ip = _run_cmd(["ip", "-4", "-o", "addr", "show", "dev", iface], timeout=2.0)
            m = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)", r_ip.stdout or "")
            if m:
                ip_addr = m.group(1)
            r_gw = _run_cmd(["ip", "-4", "route", "show", "dev", iface], timeout=2.0)
            mg = re.search(r"default\s+via\s+(\d+\.\d+\.\d+\.\d+)", r_gw.stdout or "")
            if mg:
                gateway_ip = mg.group(1)
        except Exception:
            pass

    if not ip_addr:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("8.8.8.8", 80))
                cand = s.getsockname()[0]
                if cand and not cand.startswith("127."):
                    ip_addr = cand
        except Exception:
            pass

    if shutil.which("nmcli"):
        try:
            r_nm = _run_cmd(
                ["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL", "device", "wifi", "list", "ifname", iface],
                timeout=3.5,
            )
            for ln in (r_nm.stdout or "").splitlines():
                if ln.startswith("yes:"):
                    parts = ln.split(":")
                    if len(parts) >= 3:
                        ssid = parts[1]
                        if parts[2].isdigit():
                            signal_pct = int(parts[2])
                    break
        except Exception:
            pass

    if not ssid and shutil.which("iwgetid"):
        try:
            r_iw = _run_cmd(["iwgetid", iface, "-r"], timeout=2.0)
            ssid = (r_iw.stdout or "").strip()
        except Exception:
            pass

    if shutil.which("iw"):
        try:
            r_ps = _run_cmd(["iw", "dev", iface, "get", "power_save"], timeout=2.0)
            if "off" in (r_ps.stdout or "").lower():
                power_save = "OFF (Fast)"
            elif "on" in (r_ps.stdout or "").lower():
                power_save = "ON"
        except Exception:
            pass

    if shutil.which("systemctl"):
        try:
            r_wd = _run_cmd(["systemctl", "is-active", "robot-wifi-watchdog.service"], timeout=2.0)
            watchdog_active = (r_wd.stdout or "").strip() == "active"
        except Exception:
            pass

    hostname = socket.gethostname() or "waiter-robot"
    return {
        "ok": True,
        "iface": iface,
        "connected": bool(ssid or ip_addr),
        "ssid": ssid,
        "configured_ssid": configured_ssid or ssid,
        "signal_pct": signal_pct,
        "ip": ip_addr,
        "gateway_ip": gateway_ip,
        "power_save": power_save,
        "watchdog_active": watchdog_active,
        "mdns_url": f"https://{hostname}.local:8443",
        "ip_url": f"https://{ip_addr}:8443" if ip_addr else "",
    }


def scan_wifi_networks(iface: str = "wlan0") -> List[Dict[str, object]]:
    """Scan nearby Phone Hotspots and Wi-Fi routers via NetworkManager."""
    nets: List[Dict[str, object]] = []
    if not shutil.which("nmcli"):
        return nets
    try:
        _run_cmd(["sudo", "-n", "nmcli", "device", "wifi", "rescan", "ifname", iface], timeout=4.0)
        res = _run_cmd(
            ["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "device", "wifi", "list", "ifname", iface],
            timeout=4.5,
        )
        seen: set[str] = set()
        for ln in (res.stdout or "").splitlines():
            parts = ln.split(":")
            if len(parts) < 4:
                continue
            in_use = parts[0].strip() == "*"
            ssid = parts[1].strip()
            if not ssid or ssid in seen:
                continue
            seen.add(ssid)
            sig = int(parts[2]) if parts[2].strip().isdigit() else 0
            sec = parts[3].strip() or "OPEN"
            nets.append({"ssid": ssid, "signal_pct": sig, "security": sec, "in_use": in_use})
        nets.sort(key=lambda x: (not bool(x["in_use"]), -int(x["signal_pct"])))
    except Exception as exc:
        logger.debug("Wi-Fi scan error: %s", exc)
    return nets


def configure_phone_hotspot(ssid: str, password: str = "", iface: str = "wlan0") -> Dict[str, object]:
    """Save Phone Hotspot SSID/password into /etc/default/robot-wifi-hotspot & connect immediately with infinite retries."""
    clean_ssid = (ssid or "").strip()
    clean_pass = (password or "").strip()
    if not clean_ssid:
        return {"ok": False, "error": "කරුණාකර Phone Wi-Fi Hotspot නම (SSID) ඇතුළත් කරන්න."}
    if clean_pass and len(clean_pass) < 8:
        return {"ok": False, "error": "Wi-Fi මුරපදය (Password) අවම වශයෙන් අකුරු/ඉලක්කම් 8ක් විය යුතුය."}

    # Persist for 1.5s robot-wifi-watchdog.service (root-only 0600 permissions)
    q_ssid = clean_ssid.replace('"', '\\"')
    q_pass = clean_pass.replace('"', '\\"')
    env_body = f'HOTSPOT_SSID="{q_ssid}"\nHOTSPOT_PASS="{q_pass}"\n'
    try:
        proc = subprocess.run(
            ["sudo", "-n", "tee", str(HOTSPOT_ENV_FILE)],
            input=env_body,
            capture_output=True,
            text=True,
            timeout=4.0,
            check=False,
        )
        if proc.returncode == 0:
            _run_cmd(["sudo", "-n", "chmod", "600", str(HOTSPOT_ENV_FILE)], timeout=2.0)
    except Exception:
        pass

    connected_ok = False
    output_msg = ""
    if shutil.which("nmcli"):
        try:
            if shutil.which("iw"):
                _run_cmd(["sudo", "-n", "iw", "reg", "set", "LK"], timeout=2.0)
                _run_cmd(["sudo", "-n", "iw", "dev", iface, "set", "power_save", "off"], timeout=2.0)
            _run_cmd(["sudo", "-n", "nmcli", "device", "wifi", "rescan", "ifname", iface, "ssid", clean_ssid], timeout=4.0)

            # Resolve exact case of SSID if currently broadcasting
            target_ssid = clean_ssid
            for net in scan_wifi_networks(iface):
                if str(net["ssid"]).lower() == clean_ssid.lower():
                    target_ssid = str(net["ssid"])
                    break

            cmd = ["sudo", "-n", "nmcli", "--wait", "12", "device", "wifi", "connect", target_ssid, "ifname", iface]
            if clean_pass:
                cmd.extend(["password", clean_pass])
            r_con = _run_cmd(cmd, timeout=14.0)
            output_msg = ((r_con.stdout or "") + " " + (r_con.stderr or "")).strip()
            connected_ok = r_con.returncode == 0

            # Even if phone hotspot isn't turned on yet, pre-create hardened autoconnect profile so Pi joins the instant Hotspot turns ON!
            if not connected_ok and clean_pass:
                _run_cmd(["sudo", "-n", "nmcli", "connection", "delete", target_ssid], timeout=3.0)
                _run_cmd(
                    [
                        "sudo", "-n", "nmcli", "connection", "add",
                        "type", "wifi", "ifname", iface,
                        "con-name", target_ssid, "ssid", target_ssid,
                        "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", clean_pass,
                    ],
                    timeout=5.0,
                )
            _run_cmd(
                [
                    "sudo", "-n", "nmcli", "connection", "modify", target_ssid,
                    "connection.autoconnect", "yes",
                    "connection.autoconnect-priority", "250",
                    "connection.autoconnect-retries", "0",
                    "802-11-wireless.bssid", "",
                    "802-11-wireless.powersave", "2",
                    "802-11-wireless-security.pmf", "1",
                    "ipv4.dhcp-timeout", "10",
                ],
                timeout=4.0,
            )
        except Exception as exc:
            output_msg = str(exc)

    st = get_wifi_status(iface)
    return {
        "ok": True,
        "connected_now": connected_ok or bool(st.get("connected")),
        "target_ssid": clean_ssid,
        "message": output_msg[:240],
        "status": st,
    }


def trigger_fast_reconnect(iface: str = "wlan0") -> Dict[str, object]:
    """Trigger immediate Wi-Fi power-save disable + regdomain LK + rescan + reconnect."""
    if shutil.which("iw"):
        _run_cmd(["sudo", "-n", "iw", "reg", "set", "LK"], timeout=2.0)
        _run_cmd(["sudo", "-n", "iw", "dev", iface, "set", "power_save", "off"], timeout=2.0)
    if shutil.which("systemctl"):
        _run_cmd(["sudo", "-n", "systemctl", "restart", "robot-wifi-watchdog.service"], timeout=4.0)
    if shutil.which("nmcli"):
        _run_cmd(["sudo", "-n", "nmcli", "device", "wifi", "rescan", "ifname", iface], timeout=4.0)
        _run_cmd(["sudo", "-n", "nmcli", "--wait", "8", "device", "connect", iface], timeout=9.0)
    return get_wifi_status(iface)

