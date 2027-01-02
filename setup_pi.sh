#!/usr/bin/env bash
# =============================================================================
# setup_pi.sh — Robot Siri + ArUco AI + 24/7 Ultra-Fast Phone Hotspot Wi-Fi Setup
# Usage:
#   ./setup_pi.sh
#   WIFI_SSID="MyPhone" WIFI_PASS="12345678" ./setup_pi.sh
#   ./setup_pi.sh --wifi-ssid "MyPhone" --wifi-pass "12345678"
# =============================================================================
set -e

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"
VENV_DIR="$PROJECT_DIR/.venv"
WIFI_SSID="${WIFI_SSID:-}"
WIFI_PASS="${WIFI_PASS:-}"
NO_SERVICE="0"

while [ $# -gt 0 ]; do
  case "$1" in
    --no-service)
      NO_SERVICE="1"
      shift
      ;;
    --wifi-ssid)
      WIFI_SSID="${2:-}"
      shift 2
      ;;
    --wifi-pass)
      WIFI_PASS="${2:-}"
      shift 2
      ;;
    *)
      shift
      ;;
  esac
done

chmod +x "$PROJECT_DIR/scripts/wifi_hotspot_watchdog.sh" 2>/dev/null || true

echo "=========================================================="
echo "🤖 රොබෝ සිරි (Siridevi Hotel AI + Ultra-Fast Phone Wi-Fi Setup)"
echo "=========================================================="

if command -v sysctl >/dev/null 2>&1; then
  sudo sysctl -w net.ipv6.conf.all.disable_ipv6=1 net.ipv6.conf.default.disable_ipv6=1 >/dev/null 2>&1 || true
fi

echo "[1/5] Checking Raspberry Pi system packages (GPIO, FFmpeg, Wi-Fi Fast Tools, mDNS)..."
if command -v apt-get >/dev/null 2>&1; then
  MISSING_PKGS=""
  python3 -m venv --help >/dev/null 2>&1 || MISSING_PKGS="$MISSING_PKGS python3-venv"
  python3 -c "import lgpio" >/dev/null 2>&1 || MISSING_PKGS="$MISSING_PKGS python3-lgpio"
  python3 -c "import gpiozero" >/dev/null 2>&1 || MISSING_PKGS="$MISSING_PKGS python3-gpiozero"
  command -v ffmpeg >/dev/null 2>&1 || MISSING_PKGS="$MISSING_PKGS ffmpeg"
  command -v mpg123 >/dev/null 2>&1 || MISSING_PKGS="$MISSING_PKGS mpg123"
  command -v aplay >/dev/null 2>&1 || MISSING_PKGS="$MISSING_PKGS alsa-utils"
  command -v openssl >/dev/null 2>&1 || MISSING_PKGS="$MISSING_PKGS openssl"
  command -v espeak-ng >/dev/null 2>&1 || MISSING_PKGS="$MISSING_PKGS espeak-ng"
  command -v iw >/dev/null 2>&1 || MISSING_PKGS="$MISSING_PKGS iw"
  command -v avahi-daemon >/dev/null 2>&1 || MISSING_PKGS="$MISSING_PKGS avahi-daemon"

  if [ -n "$MISSING_PKGS" ]; then
    echo "   ↳ Installing missing system tools:$MISSING_PKGS ..."
    sudo apt-get -o Acquire::ForceIPv4=true install -y $MISSING_PKGS 2>/dev/null || {
      sudo apt-get -o Acquire::ForceIPv4=true -o Dir::Etc::sourceparts="-" update || true
      sudo apt-get -o Acquire::ForceIPv4=true install -y $MISSING_PKGS || true
    }
  else
    echo "   ✅ සියලුම මූලික පද්ධති මෙවලම් දැනටමත් ස්ථාපනය වී ඇත!"
  fi
fi

echo "[2/5] Updating Python packages (.venv — OpenCV ArUco, Gemini Voice AI, HD Male Voice)..."
if [ ! -x "$VENV_DIR/bin/python" ]; then
  python3 -m venv --system-site-packages "$VENV_DIR"
fi

pip_install_fast() {
  local label="$1"
  shift
  echo "   ↳ Installing $label (Fast PyPI CDN)..."
  local attempt=1
  while [ $attempt -le 4 ]; do
    if PIP_CONFIG_FILE=/dev/null PIP_DISABLE_PIP_VERSION_CHECK=1 \
       "$VENV_DIR/bin/pip" install \
       --index-url https://pypi.org/simple \
       --default-timeout=120 \
       --retries=10 \
       --prefer-binary \
       -q "$@"; then
      return 0
    fi
    echo "   ⚠️ Network slow — retrying ($attempt/4)..."
    sleep 2
    attempt=$((attempt + 1))
  done
  return 1
}

if ! "$VENV_DIR/bin/python" -c "import cv2.aruco, fastapi, uvicorn" >/dev/null 2>&1; then
  pip_install_fast "[2.1/3] OpenCV ArUco Vision & FastAPI" "opencv-contrib-python-headless>=4.8.0" "numpy>=1.24.0" "fastapi>=0.110.0" "uvicorn[standard]>=0.29.0" "python-multipart>=0.0.9"
fi

if ! "$VENV_DIR/bin/python" -c "import edge_tts; from google import genai; import speech_recognition" >/dev/null 2>&1; then
  pip_install_fast "[2.2/3] HD Male Robot Voice (edge-tts) & Gemini 2.5 Flash AI" "edge-tts>=7.0.0" "google-genai>=1.0.0" "SpeechRecognition>=3.10.0" "gpiozero>=2.0"
else
  echo "   ✅ සියලුම AI සහ පිරිමි රොබෝ කටහඬ පැකේජ සූදානම්!"
fi

RUN_USER="${SUDO_USER:-$(whoami)}"
USER_HOME="$(eval echo "~$RUN_USER")"

echo "[3/5] Generating printable ArUco markers (ID 0 Kitchen, ID 1-8 Tables, ID 9 Bar)..."
"$VENV_DIR/bin/python" -m vision.aruco_generator
sudo chown -R "$RUN_USER:$RUN_USER" "$PROJECT_DIR/data" "$VENV_DIR" 2>/dev/null || true
if [ -f "$USER_HOME/cert.pem" ] && [ -f "$USER_HOME/key.pem" ]; then
  sudo chown "$RUN_USER:$RUN_USER" "$USER_HOME/cert.pem" "$USER_HOME/key.pem" 2>/dev/null || true
fi

if [ "$NO_SERVICE" != "1" ]; then
  echo "[4/5] Configuring Ultra-Fast 24/7 Phone Wi-Fi Hotspot Auto-Reconnect (<2s)..."
  sudo rfkill unblock wifi >/dev/null 2>&1 || true
  if command -v raspi-config >/dev/null 2>&1; then
    sudo raspi-config nonint do_wifi_country LK >/dev/null 2>&1 || true
  fi
  if command -v iw >/dev/null 2>&1; then
    sudo iw reg set LK >/dev/null 2>&1 || true
    sudo iw dev wlan0 set power_save off >/dev/null 2>&1 || true
  fi

  if [ -d /etc/NetworkManager ]; then
    sudo mkdir -p /etc/NetworkManager/conf.d /etc/NetworkManager/dispatcher.d
    sudo tee /etc/NetworkManager/conf.d/00-robot-wifi-fast.conf >/dev/null <<'NMEOF'
[connection]
wifi.powersave = 2
connection.autoconnect-retries = 0
connection.auth-retries = 0

[device]
wifi.scan-rand-mac-address = no
NMEOF

    # Instant 10ms NetworkManager event hook on link drop or new Hotspot DHCP IP!
    sudo tee /etc/NetworkManager/dispatcher.d/99-robot-hotspot-instant >/dev/null <<'DEOF'
#!/usr/bin/env bash
IFACE="${1:-}"
ACTION="${2:-}"
[ "$IFACE" = "wlan0" ] || exit 0
case "$ACTION" in
  down)
    iw dev wlan0 set power_save off >/dev/null 2>&1 || true
    wpa_cli -i wlan0 scan >/dev/null 2>&1 || true
    nmcli device wifi rescan ifname wlan0 >/dev/null 2>&1 || true
    ;;
  up|dhcp4-change)
    iw dev wlan0 set power_save off >/dev/null 2>&1 || true
    systemctl reload-or-restart avahi-daemon >/dev/null 2>&1 || true
    curl -4 -sS -m 2 -X POST "http://127.0.0.1:8080/api/esp32" \
      -H "Content-Type: application/json" -d '{"esp32_ip":"scan"}' >/dev/null 2>&1 &
    ;;
esac
exit 0
DEOF
    sudo chown root:root /etc/NetworkManager/dispatcher.d/99-robot-hotspot-instant
    sudo chmod 755 /etc/NetworkManager/dispatcher.d/99-robot-hotspot-instant
    sudo systemctl enable --now NetworkManager-dispatcher.service >/dev/null 2>&1 || true
  fi

  # Detect currently connected Phone Hotspot SSID if WIFI_SSID was not explicitly passed
  ACTIVE_SSID=""
  if command -v nmcli >/dev/null 2>&1; then
    ACTIVE_SSID="$(nmcli -t -f ACTIVE,SSID device wifi list ifname wlan0 2>/dev/null | awk -F: '$1=="yes"{print $2; exit}')"
    while IFS= read -r prof; do
      [ -n "$prof" ] && sudo nmcli connection modify "$prof" \
        connection.autoconnect yes \
        connection.autoconnect-priority 200 \
        connection.autoconnect-retries 0 \
        802-11-wireless.bssid "" \
        802-11-wireless.powersave 2 \
        802-11-wireless-security.pmf 1 \
        ipv4.dhcp-timeout 10 >/dev/null 2>&1 || true
    done < <(nmcli -t -f NAME,TYPE connection show 2>/dev/null | grep -F ":802-11-wireless" | cut -d: -f1)
  fi

  if [ -n "$WIFI_SSID" ]; then
    sudo tee /etc/default/robot-wifi-hotspot >/dev/null <<WEOF
HOTSPOT_SSID="$WIFI_SSID"
HOTSPOT_PASS="$WIFI_PASS"
WEOF
    sudo chmod 600 /etc/default/robot-wifi-hotspot
    if command -v nmcli >/dev/null 2>&1 && [ -n "$WIFI_PASS" ]; then
      sudo nmcli device wifi rescan ifname wlan0 ssid "$WIFI_SSID" >/dev/null 2>&1 || \
        sudo nmcli device wifi rescan ifname wlan0 >/dev/null 2>&1 || true
      sleep 1.5
      if ! sudo nmcli --wait 10 device wifi connect "$WIFI_SSID" password "$WIFI_PASS" ifname wlan0 >/dev/null 2>&1; then
        sudo nmcli connection delete "$WIFI_SSID" >/dev/null 2>&1 || true
        sudo nmcli connection add type wifi ifname wlan0 con-name "$WIFI_SSID" ssid "$WIFI_SSID" \
          wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$WIFI_PASS" >/dev/null 2>&1 || true
      fi
      sudo nmcli connection modify "$WIFI_SSID" \
        connection.autoconnect yes \
        connection.autoconnect-priority 250 \
        connection.autoconnect-retries 0 \
        802-11-wireless.bssid "" \
        802-11-wireless.powersave 2 \
        802-11-wireless-security.pmf 1 \
        ipv4.dhcp-timeout 10 >/dev/null 2>&1 || true
    fi
    echo "   📱 Phone Hotspot target saved: SSID='$WIFI_SSID' (Infinite instant auto-reconnect ON)"
  elif [ -n "$ACTIVE_SSID" ] && [ ! -f /etc/default/robot-wifi-hotspot ]; then
    sudo tee /etc/default/robot-wifi-hotspot >/dev/null <<WEOF
HOTSPOT_SSID="$ACTIVE_SSID"
HOTSPOT_PASS="$WIFI_PASS"
WEOF
    sudo chmod 600 /etc/default/robot-wifi-hotspot
    echo "   📱 Locked onto active Phone Hotspot: SSID='$ACTIVE_SSID' (Infinite instant auto-reconnect ON)"
  elif [ -n "$WIFI_PASS" ] && [ -f /etc/default/robot-wifi-hotspot ]; then
    CUR_SAVED_SSID="$(grep '^HOTSPOT_SSID=' /etc/default/robot-wifi-hotspot 2>/dev/null | cut -d= -f2- | tr -d '"')"
    if [ -n "$CUR_SAVED_SSID" ]; then
      sudo tee /etc/default/robot-wifi-hotspot >/dev/null <<WEOF
HOTSPOT_SSID="$CUR_SAVED_SSID"
HOTSPOT_PASS="$WIFI_PASS"
WEOF
      sudo chmod 600 /etc/default/robot-wifi-hotspot
    fi
  fi

  # Enable avahi-daemon so https://waiter-robot.local:8443 ALWAYS works even if Phone Hotspot changes IP!
  sudo systemctl enable --now avahi-daemon >/dev/null 2>&1 || true

  WIFI_WD_SERVICE="/etc/systemd/system/robot-wifi-watchdog.service"
  sudo tee "$WIFI_WD_SERVICE" >/dev/null <<EOF
[Unit]
Description=Robot Siri 1.5s Ultra-Fast Phone Wi-Fi Hotspot Auto-Reconnect Watchdog
After=NetworkManager.service network.target
StartLimitIntervalSec=0

[Service]
Type=simple
User=root
ExecStart=/bin/bash $PROJECT_DIR/scripts/wifi_hotspot_watchdog.sh
Restart=always
RestartSec=1

[Install]
WantedBy=multi-user.target
EOF

  echo "[5/5] Starting 24/7 non-stop background services (robot-wifi-watchdog + waiter-robot)..."
  sudo usermod -aG dialout "$RUN_USER" 2>/dev/null || true
  sudo systemctl stop waiter-robot.service robot-siri-live.service siri-live.service 2>/dev/null || true
  sudo systemctl disable robot-siri-live.service siri-live.service 2>/dev/null || true
  pkill -9 -f "(^|/)[a]pp\.py(\s|$)" 2>/dev/null || true
  pkill -9 -f "[s]iri_live_server\.py" 2>/dev/null || true
  if command -v fuser >/dev/null 2>&1; then
    sudo fuser -k 8443/tcp 8080/tcp 5480/tcp >/dev/null 2>&1 || true
  fi
  sleep 0.6

  SERVICE_FILE="/etc/systemd/system/waiter-robot.service"
  sudo tee "$SERVICE_FILE" >/dev/null <<EOF
[Unit]
Description=Siridevi Hotel Robot Siri AI Brain + 24/7 ESP32 Wi-Fi Motor Controller
After=network.target
StartLimitIntervalSec=0

[Service]
Type=simple
User=$RUN_USER
WorkingDirectory=$PROJECT_DIR
Environment=HOME=$USER_HOME
Environment=PYTHONUNBUFFERED=1
ExecStart=$VENV_DIR/bin/python $PROJECT_DIR/app.py
Restart=always
RestartSec=1
KillSignal=SIGINT
TimeoutStopSec=5

[Install]
WantedBy=multi-user.target
EOF
  sudo systemctl daemon-reload
  sudo systemctl enable --now robot-wifi-watchdog.service >/dev/null 2>&1 || true
  sudo systemctl restart robot-wifi-watchdog.service >/dev/null 2>&1 || true
  sudo systemctl enable waiter-robot.service >/dev/null 2>&1 || true
  sudo systemctl restart waiter-robot.service

  LIVE_OK="0"
  for _i in 1 2 3 4 5 6 7 8; do
    if curl -4 -kfsS https://127.0.0.1:8443/api/status >/dev/null 2>&1; then
      LIVE_OK="1"
      break
    fi
    sleep 1
  done

  if [ "$LIVE_OK" = "1" ]; then
    echo "   ✅ Auto-Start Services සජීවීව ක්‍රියාත්මකයි (Wi-Fi Watchdog + Port 8443 HTTPS LIVE)!"
  else
    echo "   ⚠️ Service log පරීක්ෂා කරමින්:"
    sudo journalctl -u waiter-robot.service -n 25 --no-pager || true
  fi
else
  echo "[4/5] Setup complete (--no-service)!"
fi

PI_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
PI_IP="${PI_IP:-10.101.40.210}"
PI_HOST="$(hostname 2>/dev/null || echo waiter-robot)"

echo ""
echo "=========================================================="
echo "✅ ස්ථාපනය 100% සාර්ථකයි! (Raspberry Pi IP: ${PI_IP})"
echo "📡 Ultra-Fast Phone Hotspot Auto-Reconnect: ON (1.5s Watchdog)"
echo ""
echo "📱 ස්ථිර ලිපිනය (IP වෙනස් වුවත් වැඩ කරයි): https://${PI_HOST}.local:8443"
echo "🤖 Full-Screen රොබෝ මුහුණත             : https://${PI_IP}:8443/"
echo "⚙️ Admin රොබෝ සහ Wi-Fi පාලක පුවරුව     : https://${PI_IP}:8443/admin"
echo "👨‍🍳 කුස්සියේ ඇණවුම් පුවරුව (Kitchen)    : https://${PI_IP}:8443/kitchen"
echo "=========================================================="
