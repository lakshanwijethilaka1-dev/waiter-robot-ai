"""FastAPI + WebSocket server for the Raspberry Pi Waiter Robot AI.

Serves both:
  - HTTPS (port 8443 by default) with an auto-generated self-signed TLS cert so
    any Phone or Tablet browser can stream its Camera + Microphone directly.
  - HTTP  (port 8080 by default) for instant dashboard access & printable ArUco sheets.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging
from pathlib import Path
import socket
import subprocess
import threading
from typing import Optional

import cv2
from fastapi import FastAPI, Query, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
import numpy as np
from pydantic import BaseModel
import uvicorn

from config import BASE_DIR, MARKERS_DIR, SSL_CERT_FILE, SSL_KEY_FILE, RobotConfig
from core.state_machine import WaiterRobotController
from vision.aruco_generator import generate_all_markers
from voice.voice_assistant import synthesize_tts_mp3

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("waiter_robot.server")

WEB_DIR = BASE_DIR / "web"

# Ensure printable ArUco markers exist before mounting static files
MARKERS_DIR.mkdir(parents=True, exist_ok=True)
generate_all_markers()

robot = WaiterRobotController()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    robot.start()
    yield
    robot.stop()


app = FastAPI(title="Waiter Robot AI", lifespan=lifespan)
app.mount("/markers_static", StaticFiles(directory=str(MARKERS_DIR)), name="markers_static")


class VoiceRequest(BaseModel):
    transcript: str


class ListeningRequest(BaseModel):
    active: bool


class ManualDriveRequest(BaseModel):
    direction: str
    speed: float = 0.45


class CameraSourceRequest(BaseModel):
    source: str


@app.get("/", response_class=HTMLResponse)
async def index_page():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/markers", response_class=HTMLResponse)
async def markers_page():
    return FileResponse(WEB_DIR / "markers.html")


@app.get("/api/status")
async def api_status():
    return robot.get_telemetry()


@app.post("/api/dispatch/{marker_id}")
async def api_dispatch(marker_id: int):
    return robot.dispatch_to_destination(marker_id)


@app.post("/api/confirm_pickup")
async def api_confirm_pickup():
    return robot.confirm_order_picked_up()


@app.post("/api/stop")
async def api_stop():
    return robot.emergency_stop()


@app.post("/api/reset")
async def api_reset():
    return robot.reset_to_idle()


@app.post("/api/manual")
async def api_manual(req: ManualDriveRequest):
    return robot.manual_drive(req.direction, req.speed)


@app.post("/api/listening")
async def api_listening(req: ListeningRequest):
    robot.set_listening(req.active)
    return {"ok": True, "state": robot.state.value}


@app.post("/api/voice")
async def api_voice(req: VoiceRequest):
    return robot.handle_voice_transcript(req.transcript)


@app.post("/api/camera_source")
async def api_camera_source(req: CameraSourceRequest):
    robot.cfg.vision.camera_source = req.source.strip()
    robot.cfg.save()
    return {"ok": True, "camera_source": robot.cfg.vision.camera_source}


@app.post("/api/calibrate/capture")
async def api_calibrate_capture():
    frame = robot.latest_raw_bgr
    if frame is None:
        return {"ok": False, "message": "කැමරා රූපයක් තවම ලැබී නැත (No camera frame available yet)."}
    found, _ = robot.calibrator.add_frame(frame)
    count = len(robot.calibrator.img_points)
    if found:
        return {"ok": True, "samples": count, "message": f"Chessboard හඳුනාගත්තා! සාම්පල ගණන: {count} (අවම 4ක් අවශ්‍යයි)."}
    return {"ok": False, "samples": count, "message": "Chessboard කොටු පැහැදිලිව පෙනුණේ නැත. ආලෝකය සහ කෝණය වෙනස් කර නැවත උත්සාහ කරන්න."}


@app.post("/api/calibrate/solve")
async def api_calibrate_solve():
    try:
        res = robot.calibrator.calibrate_and_save()
        robot.detector.reload_calibration()
        return {
            "ok": True,
            **res,
            "message": f"Camera Calibration සාර්ථකයි! (RMS error: {res['rms_error']})",
        }
    except Exception as exc:
        return {"ok": False, "message": str(exc)}


@app.get("/api/tts")
async def api_tts(text: str = Query(..., max_length=300)):
    mp3 = await asyncio.to_thread(synthesize_tts_mp3, text, "si")
    if mp3 is None:
        return Response(status_code=204)
    return Response(content=mp3, media_type="audio/mpeg")


@app.websocket("/ws/camera")
async def ws_camera(ws: WebSocket):
    """Receives binary JPEG frames streamed from the Phone/Tablet browser camera."""
    await ws.accept()
    logger.info("Phone/Tablet browser camera connected over WebSocket.")
    try:
        while True:
            data = await ws.receive_bytes()
            await asyncio.to_thread(robot.ingest_jpeg_frame, data)
            await ws.send_json({"ok": True, "detections": len(robot.latest_detections)})
    except WebSocketDisconnect:
        logger.info("Phone/Tablet browser camera disconnected.")
    except Exception as exc:
        logger.debug("Camera WebSocket closed: %s", exc)


def _placeholder_jpeg() -> bytes:
    img = np.zeros((360, 480, 3), dtype=np.uint8)
    img[:] = (22, 28, 48)
    cv2.putText(
        img,
        "Waiting for Phone / Tablet Camera...",
        (42, 175),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.68,
        (56, 189, 248),
        2,
        cv2.LINE_AA,
    )
    cv2.putText(
        img,
        "Tap 'Phone/Tab Camera ON' or set IP Webcam URL",
        (38, 210),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.48,
        (180, 190, 210),
        1,
        cv2.LINE_AA,
    )
    _, buf = cv2.imencode(".jpg", img)
    return buf.tobytes()


@app.get("/api/video_feed")
async def api_video_feed():
    """Multipart MJPEG stream of OpenCV ArUco annotated HUD frames."""
    placeholder = _placeholder_jpeg()

    async def _gen():
        while True:
            frame = robot.latest_annotated_jpeg or placeholder
            yield (
                b"--frame\r\n"
                b"Content-Type: image/jpeg\r\n\r\n" + frame + b"\r\n"
            )
            await asyncio.sleep(0.1)

    return StreamingResponse(_gen(), media_type="multipart/x-mixed-replace; boundary=frame")


def get_local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "10.101.40.210"


def ensure_self_signed_ssl(cert_path: Path = SSL_CERT_FILE, key_path: Path = SSL_KEY_FILE) -> bool:
    """Generate a self-signed TLS certificate so mobile browsers allow camera & mic access."""
    if cert_path.exists() and key_path.exists():
        return True
    cert_path.parent.mkdir(parents=True, exist_ok=True)
    ip = get_local_ip()
    try:
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                str(key_path),
                "-out",
                str(cert_path),
                "-days",
                "825",
                "-subj",
                f"/CN={ip}",
                "-addext",
                f"subjectAltName=IP:{ip},DNS:waiter-robot.local,DNS:localhost",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except Exception as exc:
        logger.warning("Could not generate self-signed SSL cert (%s)", exc)
        return False


def main() -> None:
    cfg = robot.cfg
    ip = get_local_ip()
    has_ssl = ensure_self_signed_ssl()

    if has_ssl:
        # Run plain HTTP in a helper thread and HTTPS on main thread
        def _run_http():
            uvicorn.run(app, host=cfg.host, port=cfg.http_port, log_level="warning")

        threading.Thread(target=_run_http, daemon=True).start()
        logger.info("==========================================================")
        logger.info("🤖 WAITER ROBOT AI SERVER READY!")
        logger.info("📱 Phone/Tablet Camera + Voice (HTTPS): https://%s:%d", ip, cfg.https_port)
        logger.info("🎛️ Remote Dashboard / Markers  (HTTP) : http://%s:%d", ip, cfg.http_port)
        logger.info("🖨️ Printable ArUco Sheet              : http://%s:%d/markers", ip, cfg.http_port)
        logger.info("==========================================================")
        uvicorn.run(
            app,
            host=cfg.host,
            port=cfg.https_port,
            ssl_certfile=str(SSL_CERT_FILE),
            ssl_keyfile=str(SSL_KEY_FILE),
            log_level="info",
        )
    else:
        logger.info("🤖 Waiter Robot AI running on http://%s:%d", ip, cfg.http_port)
        uvicorn.run(app, host=cfg.host, port=cfg.http_port, log_level="info")


if __name__ == "__main__":
    main()
