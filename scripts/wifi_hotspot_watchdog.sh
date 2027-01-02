#!/usr/bin/env bash
# =============================================================================
# wifi_hotspot_watchdog.sh — Ultra-Fast 24/7 Phone Wi-Fi Hotspot Auto-Reconnect
# Runs continuously on Raspberry Pi (robot-wifi-watchdog.service):
#   1. Sets Sri Lanka regulatory domain (LK) so all 2.4GHz/5GHz hotspot channels show
#   2. Clears pinned BSSID & sets PMF=1 (fixes Android Hotspot MAC randomization & WPA2/WPA3 PMF drops on Raspberry Pi brcmfmac!)
#   3. Disables Wi-Fi Power Save & never interrupts an in-progress WPA/DHCP handshake
#   4. Matches saved profiles (including 'preconfigured') by real SSID & directed probe
#   5. Refreshes mDNS (waiter-robot.local) whenever Phone Hotspot assigns a new IP
# =============================================================================
set -u

IFACE="${ROBOT_WIFI_IFACE:-wlan0}"
CONF_ENV="/etc/default/robot-wifi-hotspot"
FAIL_PINGS=0
LAST_IP=""

log_msg() {
  echo "[robot-wifi-watchdog] $*"
}

unlock_radio_and_regdomain() {
  rfkill unblock wifi >/dev/null 2>&1 || true
  if command -v iw >/dev/null 2>&1; then
    iw reg set LK >/dev/null 2>&1 || true
    iw dev "$IFACE" set power_save off >/dev/null 2>&1 || true
  fi
  ip link set "$IFACE" up >/dev/null 2>&1 || true
}

harden_nm_profile() {
  local prof="$1"
  [ -z "$prof" ] && return 0
  # Clear pinned BSSID (Android randomizes Hotspot MAC on every toggle!) & set PMF=1 (fixes brcmfmac WPA2/WPA3 handshake failure)
  nmcli connection modify "$prof" \
    connection.autoconnect yes \
    connection.autoconnect-priority 200 \
    connection.autoconnect-retries 0 \
    802-11-wireless.bssid "" \
    802-11-wireless.powersave 2 \
    802-11-wireless-security.pmf 1 \
    ipv4.dhcp-timeout 10 >/dev/null 2>&1 || true
}

find_profile_by_ssid() {
  local want_ssid="$1"
  [ -z "$want_ssid" ] && return 1
  local prof p_ssid
  while IFS= read -r prof; do
    [ -z "$prof" ] && continue
    p_ssid="$(nmcli -g 802-11-wireless.ssid connection show "$prof" 2>/dev/null || true)"
    if [ "${p_ssid,,}" = "${want_ssid,,}" ] || [ "${prof,,}" = "${want_ssid,,}" ]; then
      echo "$prof"
      return 0
    fi
  done < <(nmcli -t -f NAME,TYPE connection show 2>/dev/null | grep -F ":802-11-wireless" | cut -d: -f1)
  return 1
}

resolve_exact_ssid() {
  local want="$1"
  [ -z "$want" ] && return 1
  local scanned exact ci
  scanned="$(nmcli -t -f SSID device wifi list ifname "$IFACE" 2>/dev/null | awk 'NF' | sort -u)"
  if [ -z "$scanned" ]; then
    echo "$want"
    return 0
  fi
  exact="$(printf '%s\n' "$scanned" | grep -Fx "$want" | head -n1 || true)"
  if [ -n "$exact" ]; then
    echo "$exact"
    return 0
  fi
  ci="$(printf '%s\n' "$scanned" | grep -Fix "$want" | head -n1 || true)"
  if [ -n "$ci" ]; then
    echo "$ci"
    return 0
  fi
  echo "$want"
}

ensure_target_profile() {
  [ -f "$CONF_ENV" ] || return 0
  HOTSPOT_SSID=""
  HOTSPOT_PASS=""
  # shellcheck disable=SC1090
  . "$CONF_ENV" 2>/dev/null || true
  [ -z "${HOTSPOT_SSID:-}" ] && return 0

  local target_ssid existing_prof
  target_ssid="$(resolve_exact_ssid "$HOTSPOT_SSID")"
  existing_prof="$(find_profile_by_ssid "$target_ssid" || true)"

  if [ -n "$existing_prof" ]; then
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

is_nm_connecting() {
  command -v nmcli >/dev/null 2>&1 || return 1
  local st
  st="$(nmcli -g GENERAL.STATE device show "$IFACE" 2>/dev/null || true)"
  case "$st" in
    40*|50*|60*|70*|80*|90*)
      return 0
      ;;
  esac
  return 1
}

DOWN_CYCLES=0

force_fast_reconnect() {
  unlock_radio_and_regdomain

  if command -v nmcli >/dev/null 2>&1; then
    # Never abort an active WPA/DHCP handshake already in progress!
    if is_nm_connecting; then
      log_msg "WPA/DHCP handshake already in progress on $IFACE — allowing completion..."
      sleep 2
      return 0
    fi

    # Self-heal wedged Broadcom brcmfmac radio state after 5 failed disconnected cycles
    if [ "$DOWN_CYCLES" -ge 5 ]; then
      log_msg "Resetting $IFACE radio state to clear stale brcmfmac association..."
      DOWN_CYCLES=0
      nmcli device disconnect "$IFACE" >/dev/null 2>&1 || true
      ip link set "$IFACE" down >/dev/null 2>&1 || true
      sleep 0.4
      ip link set "$IFACE" up >/dev/null 2>&1 || true
      nmcli radio wifi on >/dev/null 2>&1 || true
      sleep 0.8
    fi

    nmcli radio wifi on >/dev/null 2>&1 || true
    nmcli device set "$IFACE" managed yes >/dev/null 2>&1 || true

    HOTSPOT_SSID=""
    HOTSPOT_PASS=""
    if [ -f "$CONF_ENV" ]; then
      # shellcheck disable=SC1090
      . "$CONF_ENV" 2>/dev/null || true
    fi

    # Bypass wpa_supplicant's 300s disconnected scan backoff + send directed SSID probe!
    if command -v wpa_cli >/dev/null 2>&1; then
      wpa_cli -i "$IFACE" scan >/dev/null 2>&1 || true
    fi
    if [ -n "${HOTSPOT_SSID:-}" ]; then
      nmcli device wifi rescan ifname "$IFACE" ssid "$HOTSPOT_SSID" >/dev/null 2>&1 || \
        nmcli device wifi rescan ifname "$IFACE" >/dev/null 2>&1 || true
    else
      nmcli device wifi rescan ifname "$IFACE" >/dev/null 2>&1 || true
    fi
    sleep 1.4

    # Re-harden all saved profiles (clears any stale BSSID cache)
    local prof
    while IFS= read -r prof; do
      [ -n "$prof" ] && harden_nm_profile "$prof"
    done < <(nmcli -t -f NAME,TYPE connection show 2>/dev/null | grep -F ":802-11-wireless" | cut -d: -f1)
    ensure_target_profile

    # 1. Try explicit configured Phone Hotspot first
    if [ -n "${HOTSPOT_SSID:-}" ]; then
      local real_ssid target_prof
      real_ssid="$(resolve_exact_ssid "$HOTSPOT_SSID")"
      target_prof="$(find_profile_by_ssid "$real_ssid" || true)"
      if [ -n "$target_prof" ]; then
        if nmcli --wait 8 connection up "$target_prof" ifname "$IFACE" >/dev/null 2>&1; then
          log_msg "Connected to Phone Hotspot '$real_ssid' (profile '$target_prof')"
          DOWN_CYCLES=0
          return 0
        fi
      fi
      if [ -n "${HOTSPOT_PASS:-}" ]; then
        if nmcli --wait 10 device wifi connect "$real_ssid" password "$HOTSPOT_PASS" ifname "$IFACE" >/dev/null 2>&1; then
          target_prof="$(find_profile_by_ssid "$real_ssid" || echo "$real_ssid")"
          harden_nm_profile "$target_prof"
          log_msg "Associated & saved Phone Hotspot '$real_ssid'"
          DOWN_CYCLES=0
          return 0
        fi
      fi
    fi

    # 2. Match ANY currently visible Wi-Fi network against all saved profiles (including 'preconfigured')
    local vis_ssid matched_prof
    while IFS= read -r vis_ssid; do
      [ -z "$vis_ssid" ] && continue
      matched_prof="$(find_profile_by_ssid "$vis_ssid" || true)"
      if [ -n "$matched_prof" ]; then
        if nmcli --wait 8 connection up "$matched_prof" ifname "$IFACE" >/dev/null 2>&1; then
          log_msg "Auto-connected saved profile '$matched_prof' -> visible Hotspot '$vis_ssid'"
          DOWN_CYCLES=0
          return 0
        fi
      fi
    done < <(nmcli -t -f SSID device wifi list ifname "$IFACE" 2>/dev/null | awk 'NF')

    # 3. Generic autoconnect fallback
    nmcli --wait 6 device connect "$IFACE" >/dev/null 2>&1 || true
  elif command -v wpa_cli >/dev/null 2>&1; then
    wpa_cli -i "$IFACE" scan >/dev/null 2>&1 || true
    wpa_cli -i "$IFACE" reconfigure >/dev/null 2>&1 || true
    wpa_cli -i "$IFACE" reconnect >/dev/null 2>&1 || true
  fi
}

log_msg "Starting 24/7 Ultra-Fast Phone Hotspot Wi-Fi Watchdog on $IFACE..."
unlock_radio_and_regdomain

if command -v raspi-config >/dev/null 2>&1; then
  raspi-config nonint do_wifi_country LK >/dev/null 2>&1 || true
fi

if command -v nmcli >/dev/null 2>&1; then
  while IFS= read -r prof; do
    [ -n "$prof" ] && harden_nm_profile "$prof"
  done < <(nmcli -t -f NAME,TYPE connection show 2>/dev/null | grep -F ":802-11-wireless" | cut -d: -f1)
  ensure_target_profile
fi

while true; do
  if [ ! -d "/sys/class/net/$IFACE" ]; then
    sleep 2
    continue
  fi

  iw dev "$IFACE" set power_save off >/dev/null 2>&1 || true

  CUR_IP="$(ip -4 -o addr show dev "$IFACE" 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -n1)"
  OPER="$(cat "/sys/class/net/$IFACE/operstate" 2>/dev/null || echo down)"

  if [ "$OPER" != "up" ] || [ -z "$CUR_IP" ]; then
    DOWN_CYCLES=$((DOWN_CYCLES + 1))
    log_msg "Wi-Fi link down (state=$OPER, ip=${CUR_IP:-none}, try=$DOWN_CYCLES) — instant reconnect..."
    FAIL_PINGS=0
    force_fast_reconnect
    sleep 1
    continue
  fi

  DOWN_CYCLES=0

  # Detect DHCP IP change (common when Android/iPhone Hotspot restarts) & refresh mDNS + ESP32 discovery!
  if [ "$CUR_IP" != "$LAST_IP" ]; then
    ACTIVE_NOW="$(nmcli -t -f ACTIVE,SSID device wifi list ifname "$IFACE" 2>/dev/null | awk -F: '$1=="yes"{print $2; exit}')"
    log_msg "Wi-Fi LIVE on $IFACE (${ACTIVE_NOW:-connected}) -> IP: $CUR_IP"
    LAST_IP="$CUR_IP"
    if [ -n "${ACTIVE_NOW:-}" ] && [ ! -f "$CONF_ENV" ]; then
      printf 'HOTSPOT_SSID="%s"\nHOTSPOT_PASS=""\n' "$ACTIVE_NOW" > "$CONF_ENV" 2>/dev/null || true
      chmod 600 "$CONF_ENV" 2>/dev/null || true
    fi
    if command -v systemctl >/dev/null 2>&1; then
      systemctl reload-or-restart avahi-daemon >/dev/null 2>&1 || true
    fi
    if command -v curl >/dev/null 2>&1; then
      curl -4 -sS -m 2 -X POST "http://127.0.0.1:8080/api/esp32" \
        -H "Content-Type: application/json" -d '{"esp32_ip":"scan"}' >/dev/null 2>&1 &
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

  sleep 1.8
done
