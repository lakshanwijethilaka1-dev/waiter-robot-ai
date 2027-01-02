#!/usr/bin/env bash
# =============================================================================
# wifi_hotspot_watchdog.sh — Ultra-Fast 24/7 Phone Wi-Fi Hotspot Auto-Reconnect
# Runs every 1.5s on Raspberry Pi (robot-wifi-watchdog.service):
#   1. Disables Broadcom/Cypress Wi-Fi Power Save (zero sleep drops!)
#   2. Unblocks rfkill & keeps wlan0 radio awake
#   3. Immediately reconnects to Phone Hotspot (<2s) whenever link or gateway drops
#   4. Refreshes mDNS (waiter-robot.local) if Phone Hotspot assigns a new IP
# =============================================================================
set -u

IFACE="${ROBOT_WIFI_IFACE:-wlan0}"
CONF_ENV="/etc/default/robot-wifi-hotspot"
FAIL_PINGS=0
LAST_IP=""

log_msg() {
  echo "[robot-wifi-watchdog] $*"
}

resolve_exact_ssid() {
  local want="$1"
  if [ -z "$want" ]; then
    return 1
  fi
  # Match exact or case-insensitive SSID from live scan so "Lakshan" / "lakshan" both connect!
  local scanned
  scanned="$(nmcli -t -f SSID device wifi list ifname "$IFACE" 2>/dev/null | awk 'NF' | sort -u)"
  if [ -z "$scanned" ]; then
    echo "$want"
    return 0
  fi
  local exact
  exact="$(printf '%s\n' "$scanned" | grep -Fx "$want" | head -n1 || true)"
  if [ -n "$exact" ]; then
    echo "$exact"
    return 0
  fi
  local ci
  ci="$(printf '%s\n' "$scanned" | grep -Fix "$want" | head -n1 || true)"
  if [ -n "$ci" ]; then
    echo "$ci"
    return 0
  fi
  echo "$want"
}

harden_nm_profile() {
  local prof="$1"
  [ -z "$prof" ] && return 0
  nmcli connection modify "$prof" \
    connection.autoconnect yes \
    connection.autoconnect-priority 200 \
    connection.autoconnect-retries 0 \
    802-11-wireless.powersave 2 \
    ipv4.dhcp-timeout 8 >/dev/null 2>&1 || true
}

ensure_target_profile() {
  [ -f "$CONF_ENV" ] || return 0
  # shellcheck disable=SC1090
  . "$CONF_ENV" 2>/dev/null || true
  [ -z "${HOTSPOT_SSID:-}" ] && return 0

  local target_ssid
  target_ssid="$(resolve_exact_ssid "$HOTSPOT_SSID")"

  if nmcli -t -f NAME,TYPE connection show 2>/dev/null | grep -F ":802-11-wireless" | cut -d: -f1 | grep -Fixq "$target_ssid"; then
    local existing_prof
    existing_prof="$(nmcli -t -f NAME,TYPE connection show 2>/dev/null | grep -F ":802-11-wireless" | cut -d: -f1 | grep -Fix "$target_ssid" | head -n1)"
    if [ -n "${HOTSPOT_PASS:-}" ]; then
      nmcli connection modify "$existing_prof" \
        802-11-wireless.ssid "$target_ssid" \
        wifi-sec.key-mgmt wpa-psk \
        wifi-sec.psk "$HOTSPOT_PASS" >/dev/null 2>&1 || true
    fi
    harden_nm_profile "$existing_prof"
  elif [ -n "${HOTSPOT_PASS:-}" ]; then
    nmcli connection add type wifi ifname "$IFACE" con-name "$target_ssid" ssid "$target_ssid" \
      wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$HOTSPOT_PASS" >/dev/null 2>&1 || true
    harden_nm_profile "$target_ssid"
  fi
}

force_fast_reconnect() {
  rfkill unblock wifi >/dev/null 2>&1 || true
  ip link set "$IFACE" up >/dev/null 2>&1 || true
  iw dev "$IFACE" set power_save off >/dev/null 2>&1 || true

  if command -v nmcli >/dev/null 2>&1; then
    nmcli radio wifi on >/dev/null 2>&1 || true
    nmcli device set "$IFACE" managed yes >/dev/null 2>&1 || true
    nmcli device wifi rescan ifname "$IFACE" >/dev/null 2>&1 || true
    ensure_target_profile

    if [ -f "$CONF_ENV" ]; then
      # shellcheck disable=SC1090
      . "$CONF_ENV" 2>/dev/null || true
      if [ -n "${HOTSPOT_SSID:-}" ]; then
        local real_ssid
        real_ssid="$(resolve_exact_ssid "$HOTSPOT_SSID")"
        if nmcli --wait 6 connection up "$real_ssid" ifname "$IFACE" >/dev/null 2>&1; then
          log_msg "Connected directly to Phone Hotspot '$real_ssid'"
          return 0
        fi
        if [ -n "${HOTSPOT_PASS:-}" ]; then
          if nmcli --wait 8 device wifi connect "$real_ssid" password "$HOTSPOT_PASS" ifname "$IFACE" >/dev/null 2>&1; then
            harden_nm_profile "$real_ssid"
            log_msg "Associated & saved Phone Hotspot '$real_ssid'"
            return 0
          fi
        fi
      fi
    fi

    # Fallback: bring up any saved autoconnect Wi-Fi profile immediately
    nmcli --wait 6 device connect "$IFACE" >/dev/null 2>&1 || true
  elif command -v wpa_cli >/dev/null 2>&1; then
    wpa_cli -i "$IFACE" reconfigure >/dev/null 2>&1 || true
    wpa_cli -i "$IFACE" reconnect >/dev/null 2>&1 || true
  fi
}

log_msg "Starting 24/7 Ultra-Fast Phone Hotspot Wi-Fi Watchdog on $IFACE..."
rfkill unblock wifi >/dev/null 2>&1 || true
iw dev "$IFACE" set power_save off >/dev/null 2>&1 || true

if command -v nmcli >/dev/null 2>&1; then
  # Harden every existing saved Wi-Fi profile so it never stops retrying
  while IFS= read -r prof; do
    [ -n "$prof" ] && harden_nm_profile "$prof"
  done < <(nmcli -t -f NAME,TYPE connection show 2>/dev/null | grep -F ":802-11-wireless" | cut -d: -f1)
  ensure_target_profile
fi

while true; do
  if [ ! -d "/sys/class/net/$IFACE" ]; then
    sleep 3
    continue
  fi

  iw dev "$IFACE" set power_save off >/dev/null 2>&1 || true

  CUR_IP="$(ip -4 -o addr show dev "$IFACE" 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -n1)"
  OPER="$(cat "/sys/class/net/$IFACE/operstate" 2>/dev/null || echo down)"

  if [ "$OPER" != "up" ] || [ -z "$CUR_IP" ]; then
    log_msg "Wi-Fi link down (state=$OPER, ip=${CUR_IP:-none}) — triggering instant reconnect..."
    FAIL_PINGS=0
    force_fast_reconnect
    sleep 1.5
    continue
  fi

  # Detect DHCP IP change (common when Android/iPhone Hotspot restarts) & refresh mDNS!
  if [ "$CUR_IP" != "$LAST_IP" ]; then
    log_msg "Wi-Fi LIVE on $IFACE -> IP: $CUR_IP"
    LAST_IP="$CUR_IP"
    if command -v systemctl >/dev/null 2>&1; then
      systemctl reload-or-restart avahi-daemon >/dev/null 2>&1 || true
    fi
  fi

  # Verify Phone Hotspot gateway is actually reachable (catches silent stale associations!)
  GW_IP="$(ip -4 route show dev "$IFACE" 2>/dev/null | awk '/default/ {print $3; exit}')"
  if [ -n "$GW_IP" ]; then
    if ping -c 1 -W 1 "$GW_IP" >/dev/null 2>&1; then
      FAIL_PINGS=0
    else
      FAIL_PINGS=$((FAIL_PINGS + 1))
      if [ "$FAIL_PINGS" -ge 3 ]; then
        log_msg "Phone Hotspot gateway $GW_IP unreachable 3x — forcing fast re-association..."
        FAIL_PINGS=0
        force_fast_reconnect
      fi
    fi
  fi

  sleep 1.5
done
