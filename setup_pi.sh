#!/usr/bin/env bash
# =============================================================================
# setup_pi.sh — Waiter Robot AI Fast Installer for Raspberry Pi 4/5 (64-bit)
# Bypasses broken third-party apt repos (e.g. ngrok.list) & slow piwheels mirror!
# =============================================================================
set -e

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"
VENV_DIR="$PROJECT_DIR/.venv"

echo "=========================================================="
echo "🤖 Waiter Robot AI — Raspberry Pi 4/5 Setup (64-bit)"
echo "=========================================================="

# 0. Disable broken IPv6 if present so downloads don't stall
if command -v sysctl >/dev/null 2>&1; then
  sudo sysctl -w net.ipv6.conf.all.disable_ipv6=1 net.ipv6.conf.default.disable_ipv6=1 >/dev/null 2>&1 || true
fi

# 1. Install only missing system packages (ignoring broken third-party sourceparts like ngrok.list!)
echo "[1/4] Checking Raspberry Pi system packages (GPIO, OpenSSL, Audio, OpenCV libs)..."
if command -v apt-get >/dev/null 2>&1; then
  MISSING_PKGS=""
  python3 -m venv --help >/dev/null 2>&1 || MISSING_PKGS="$MISSING_PKGS python3-venv"
  python3 -c "import lgpio" >/dev/null 2>&1 || MISSING_PKGS="$MISSING_PKGS python3-lgpio"
  python3 -c "import gpiozero" >/dev/null 2>&1 || MISSING_PKGS="$MISSING_PKGS python3-gpiozero"
  command -v openssl >/dev/null 2>&1 || MISSING_PKGS="$MISSING_PKGS openssl"
  command -v espeak-ng >/dev/null 2>&1 || MISSING_PKGS="$MISSING_PKGS espeak-ng"

  if [ -n "$MISSING_PKGS" ]; then
    echo "   ↳ Installing missing system tools:$MISSING_PKGS ..."
    sudo apt-get -o Acquire::ForceIPv4=true install -y $MISSING_PKGS 2>/dev/null || {
      # Bypass broken third-party /etc/apt/sources.list.d/*.list (such as unsigned ngrok repo)
      sudo apt-get -o Acquire::ForceIPv4=true -o Dir::Etc::sourceparts="-" update || true
      sudo apt-get -o Acquire::ForceIPv4=true install -y $MISSING_PKGS || true
    }
  else
    echo "   ✅ සියලුම මූලික පද්ධති මෙවලම් දැනටමත් ස්ථාපනය වී ඇත!"
  fi
fi

# 2. Create .venv & install Python packages from fast PyPI Cloudflare CDN (bypassing slow piwheels.org)
echo "[2/4] Creating Python virtual environment (.venv) & installing AI packages..."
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
  echo "   ❌ Failed to download $label. Please check Wi-Fi and run again."
  return 1
}

if "$VENV_DIR/bin/python" -c "import cv2, numpy, fastapi, uvicorn, gtts" >/dev/null 2>&1 && \
   "$VENV_DIR/bin/python" -c "import cv2.aruco" >/dev/null 2>&1; then
  echo "   ✅ සියලුම Python පැකේජ (.venv) දැනටමත් ස්ථාපනය වී ඇත!"
else
  pip_install_fast "[2.1/3] OpenCV ArUco Vision & NumPy" "opencv-contrib-python-headless>=4.8.0" "numpy>=1.24.0"
  pip_install_fast "[2.2/3] FastAPI + WebSocket Server" "fastapi>=0.110.0" "uvicorn[standard]>=0.29.0" "python-multipart>=0.0.9"
  pip_install_fast "[2.3/3] GPIO & Sinhala Voice/TTS" "gpiozero>=2.0" "SpeechRecognition>=3.10.0" "gTTS>=2.5.0" "pyttsx3>=2.90"
fi

# 3. Generate printable ArUco markers & Calibration Chessboard
echo "[3/4] Generating printable ArUco markers & Calibration Chessboard..."
"$VENV_DIR/bin/python" -m vision.aruco_generator

# 4. Optional systemd service registration
if [ "${1:-}" = "--service" ]; then
  echo "[4/4] Registering systemd auto-start service (waiter-robot.service)..."
  SERVICE_FILE="/etc/systemd/system/waiter-robot.service"
  sudo tee "$SERVICE_FILE" >/dev/null <<EOF
[Unit]
Description=Waiter Robot AI Server (TB6612FNG + OpenCV ArUco + Full Phone/Tablet UI)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$USER
WorkingDirectory=$PROJECT_DIR
ExecStart=$VENV_DIR/bin/python $PROJECT_DIR/app.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
  sudo systemctl daemon-reload
  sudo systemctl enable --now waiter-robot.service
  echo "   ✅ systemd service started! Check logs: sudo journalctl -u waiter-robot -f"
else
  echo "[4/4] Setup complete!"
fi

PI_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
PI_IP="${PI_IP:-10.101.40.210}"

echo ""
echo "=========================================================="
echo "✅ ස්ථාපනය 100% සාර්ථකයි!"
echo ""
echo "📱 Phone හෝ Tablet බ්‍රව්සරයෙන් (Chrome) විවෘත කරන්න:"
echo "   👉 https://${PI_IP}:8443          (රොබෝ මුහුණත + සියලු සෙන්සර්)"
echo "   👉 http://${PI_IP}:8080/kitchen   (කුස්සියේ ඇණවුම් පුවරුව)"
echo "   👉 http://${PI_IP}:8080/menu?table=1 (පාරිභෝගික QR මෙනුව)"
echo "   👉 http://${PI_IP}:8080/markers   (ArUco මාකර් මුද්‍රණය කිරීමට)"
echo "=========================================================="
