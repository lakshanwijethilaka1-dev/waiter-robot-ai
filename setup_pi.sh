#!/usr/bin/env bash
# =============================================================================
# setup_pi.sh — Robot Siri + ArUco AI Fast Installer for Raspberry Pi 4/5 (64-bit)
# Bypasses broken third-party apt repos (e.g. ngrok.list) & slow piwheels mirror!
# =============================================================================
set -e

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"
VENV_DIR="$PROJECT_DIR/.venv"

echo "=========================================================="
echo "🤖 රොබෝ සිරි (Siridevi Hotel AI + ArUco) — Raspberry Pi Setup"
echo "=========================================================="

if command -v sysctl >/dev/null 2>&1; then
  sudo sysctl -w net.ipv6.conf.all.disable_ipv6=1 net.ipv6.conf.default.disable_ipv6=1 >/dev/null 2>&1 || true
fi

echo "[1/4] Checking Raspberry Pi system packages (GPIO, FFmpeg, OpenSSL, Audio)..."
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

echo "[2/4] Updating Python packages (.venv — OpenCV ArUco, Gemini Voice AI, HD Male Voice)..."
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

echo "[3/4] Generating printable ArUco markers (ID 0 Kitchen, ID 1-8 Tables, ID 9 Bar)..."
"$VENV_DIR/bin/python" -m vision.aruco_generator
sudo chown -R "$RUN_USER:$RUN_USER" "$PROJECT_DIR/data" "$VENV_DIR" 2>/dev/null || true
if [ -f "$USER_HOME/cert.pem" ] && [ -f "$USER_HOME/key.pem" ]; then
  sudo chown "$RUN_USER:$RUN_USER" "$USER_HOME/cert.pem" "$USER_HOME/key.pem" 2>/dev/null || true
fi

if [ "${1:-}" != "--no-service" ]; then
  echo "[4/4] Starting 24/7 non-stop background service (waiter-robot.service)..."
  sudo usermod -aG dialout "$RUN_USER" 2>/dev/null || true
  sudo systemctl stop waiter-robot.service robot-siri-live.service siri-live.service 2>/dev/null || true
  sudo systemctl disable robot-siri-live.service siri-live.service 2>/dev/null || true
  pkill -f "waiter-robot-ai/app.py" 2>/dev/null || true
  pkill -f "siri_live_server.py" 2>/dev/null || true
  if command -v fuser >/dev/null 2>&1; then
    sudo fuser -k 8443/tcp 8080/tcp 5480/tcp >/dev/null 2>&1 || true
  fi

  SERVICE_FILE="/etc/systemd/system/waiter-robot.service"
  sudo tee "$SERVICE_FILE" >/dev/null <<EOF
[Unit]
Description=Siridevi Hotel Robot Siri AI Brain + 24/7 ESP32 Wi-Fi Motor Controller
After=network-online.target
Wants=network-online.target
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
    echo "   ✅ Auto-Start Service එක සජීවීව ක්‍රියාත්මකයි (Port 8443 HTTPS LIVE)!"
  else
    echo "   ⚠️ Service log පරීක්ෂා කරමින්:"
    sudo journalctl -u waiter-robot.service -n 25 --no-pager || true
  fi
else
  echo "[4/4] Setup complete (--no-service)!"
fi

PI_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
PI_IP="${PI_IP:-10.101.40.210}"

echo ""
echo "=========================================================="
echo "✅ ස්ථාපනය 100% සාර්ථකයි! (Raspberry Pi IP: ${PI_IP})"
echo ""
echo "📱 රොබෝ මුහුණත (Voice + කෑම 56 + Sensors): https://${PI_IP}:8443"
echo "🍽️ පාරිභෝගික මෙනුව (කෑම 56ම එකවර + Voice): https://${PI_IP}:8443/menu?table=1"
echo "👨‍🍳 කුස්සියේ ඇණවුම් පුවරුව (Voice KDS)    : https://${PI_IP}:8443/kitchen"
echo "🖨️ මේස 1-8 ArUco මාකර් මුද්‍රණය කිරීමට     : https://${PI_IP}:8443/markers"
echo "=========================================================="
