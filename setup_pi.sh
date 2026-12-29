#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

echo "=========================================================="
echo "🤖 Waiter Robot AI — Raspberry Pi 4/5 Setup (64-bit)"
echo "=========================================================="

# Ensure broken IPv6 on local network does not hang apt/pip downloads
if command -v sysctl >/dev/null 2>&1; then
  sudo sysctl -w net.ipv6.conf.all.disable_ipv6=1 net.ipv6.conf.default.disable_ipv6=1 >/dev/null 2>&1 || true
fi

echo "[1/4] Installing Raspberry Pi system packages (GPIO, OpenSSL, Audio)..."
sudo apt-get -o Acquire::ForceIPv4=true update
sudo apt-get -o Acquire::ForceIPv4=true install -y \
  python3-venv \
  python3-pip \
  python3-lgpio \
  python3-gpiozero \
  openssl \
  espeak-ng \
  libglib2.0-0 \
  libgl1

echo "[2/4] Creating Python virtual environment (.venv with system GPIO bindings)..."
python3 -m venv --system-site-packages .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install \
  "opencv-contrib-python-headless>=4.8.0" \
  "numpy>=1.24.0" \
  "fastapi>=0.110.0" \
  "uvicorn[standard]>=0.29.0" \
  "python-multipart>=0.0.9" \
  "gpiozero>=2.0" \
  "SpeechRecognition>=3.10.0" \
  "gTTS>=2.5.0" \
  "pyttsx3>=2.90"

echo "[3/4] Generating printable ArUco markers & Calibration Chessboard..."
.venv/bin/python -m vision.aruco_generator

if [[ "${1:-}" == "--service" ]]; then
  echo "[4/4] Registering systemd auto-start service (waiter-robot.service)..."
  SERVICE_FILE="/etc/systemd/system/waiter-robot.service"
  sudo tee "$SERVICE_FILE" >/dev/null <<EOF
[Unit]
Description=Waiter Robot AI Server (TB6612FNG + OpenCV ArUco + Phone/Tablet UI)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$USER
WorkingDirectory=$PROJECT_DIR
ExecStart=$PROJECT_DIR/.venv/bin/python $PROJECT_DIR/app.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
  sudo systemctl daemon-reload
  sudo systemctl enable --now waiter-robot.service
  echo "✅ systemd service started! Check logs with: sudo journalctl -u waiter-robot -f"
else
  echo "[4/4] Setup complete!"
fi

PI_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
PI_IP="${PI_IP:-10.101.40.210}"

echo ""
echo "=========================================================="
echo "✅ ස්ථාපනය සාර්ථකයි! රොබෝවා ක්‍රියාත්මක කිරීමට:"
echo "   .venv/bin/python app.py"
echo ""
echo "📱 Phone හෝ Tablet බ්‍රව්සරයෙන් (Chrome) විවෘත කරන්න:"
echo "   👉 https://${PI_IP}:8443   (Camera + Sinhala Voice + Robot Face)"
echo "   👉 http://${PI_IP}:8080/markers  (ArUco මාකර් මුද්‍රණය කිරීමට)"
echo "=========================================================="
