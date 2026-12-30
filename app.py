"""FastAPI + WebSocket server for the Raspberry Pi Waiter Robot AI.

Connects:
  - Robot Head Phone/Tablet (Display, Camera, Auto-Torch, IMU Gyro, Accelerometer, Mic, Speaker, Battery)
  - Customer QR Menu (/menu?table=1..4)
  - Kitchen Order & Auto-Dispatch Screen (/kitchen)
  - External Ordering Webhook API (POST /api/webhook/order)
  - Printable ArUco & Calibration Sheet (/markers)
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging
from pathlib import Path
import socket
import subprocess
import threading
from typing import Dict, List, Optional

import cv2
from fastapi import FastAPI, Header, HTTPException, Query, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
import numpy as np
from pydantic import BaseModel, Field
import uvicorn

from config import BASE_DIR, MARKERS_DIR, SSL_CERT_FILE, SSL_KEY_FILE
from core.state_machine import WaiterRobotController
from vision.aruco_generator import generate_all_markers
from voice.voice_assistant import synthesize_tts_mp3

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("waiter_robot.server")

WEB_DIR = BASE_DIR / "web"

MARKERS_DIR.mkdir(parents=True, exist_ok=True)
generate_all_markers()

robot = WaiterRobotController()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    robot.start()
    yield
    robot.stop()


app = FastAPI(title="Waiter Robot AI — Full Restaurant Suite", lifespan=lifespan)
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


class OrderItemInput(BaseModel):
    id: Optional[str] = ""
    name: Optional[str] = ""
    qty: int = 1
    price_lkr: Optional[int] = None


class CreateOrderRequest(BaseModel):
    table_id: int
    items: List[OrderItemInput]
    note: str = ""
    auto_dispatch: bool = False


class OrderStatusRequest(BaseModel):
    status: str


class AutoDispatchToggleRequest(BaseModel):
    enabled: bool


# ------------------------------------------------------------------
# Web UI Pages
# ------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
async def index_page():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/menu", response_class=HTMLResponse)
async def menu_page():
    return FileResponse(WEB_DIR / "menu.html")


@app.get("/kitchen", response_class=HTMLResponse)
async def kitchen_page():
    return FileResponse(WEB_DIR / "kitchen.html")


@app.get("/markers", response_class=HTMLResponse)
async def markers_page():
    return FileResponse(WEB_DIR / "markers.html")


# ------------------------------------------------------------------
# Robot Control & Calibration API
# ------------------------------------------------------------------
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


# ------------------------------------------------------------------
# Ordering System, Kitchen Queue & External POS Webhook API
# ------------------------------------------------------------------
@app.get("/api/menu")
async def api_menu():
    return {"ok": True, "menu": robot.orders.menu}


@app.get("/api/orders")
async def api_list_orders(active_only: bool = False):
    return {
        "ok": True,
        "orders": robot.orders.list_orders(active_only=active_only),
        "queue": robot.orders.queue_summary(),
    }


@app.post("/api/orders")
async def api_create_order(req: CreateOrderRequest):
    try:
        raw_items = [i.model_dump(exclude_none=True) for i in req.items]
        order = robot.orders.create_order(
            table_id=req.table_id,
            items=raw_items,
            note=req.note,
            source="qr_menu",
            mark_ready=req.auto_dispatch,
        )
        robot._log_event(f"🧾 New QR Order #{order['order_id']} from Table {req.table_id}")
        dispatched = robot.try_dispatch_next_queued_order() if req.auto_dispatch else None
        return {"ok": True, "order": order, "dispatched": dispatched is not None}
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/webhook/order")
async def api_webhook_order(
    req: CreateOrderRequest,
    x_webhook_secret: Optional[str] = Header(default=None),
):
    """External POS / Ordering System Webhook that queues or immediately dispatches the robot."""
    if robot.cfg.webhook_secret and x_webhook_secret != robot.cfg.webhook_secret:
        raise HTTPException(status_code=401, detail="Invalid webhook secret")
    try:
        raw_items = [i.model_dump(exclude_none=True) for i in req.items]
        order = robot.orders.create_order(
            table_id=req.table_id,
            items=raw_items,
            note=req.note,
            source="webhook",
            mark_ready=req.auto_dispatch,
        )
        robot._log_event(
            f"🔗 Webhook Order #{order['order_id']} -> Table {req.table_id} (ready={req.auto_dispatch})"
        )
        dispatched = robot.try_dispatch_next_queued_order() if req.auto_dispatch else None
        return {
            "ok": True,
            "order": order,
            "dispatched_immediately": dispatched is not None,
            "robot_state": robot.state.value,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/orders/{order_id}/status")
async def api_update_order_status(order_id: int, req: OrderStatusRequest):
    updated = robot.orders.update_status(order_id, req.status)
    if updated is None:
        raise HTTPException(status_code=404, detail="Order not found")
    dispatched = None
    if req.status == "READY_FOR_ROBOT":
        dispatched = robot.try_dispatch_next_queued_order()
    return {"ok": True, "order": updated, "dispatched": dispatched is not None}


@app.post("/api/orders/auto_dispatch")
async def api_toggle_auto_dispatch(req: AutoDispatchToggleRequest):
    robot.cfg.auto_dispatch_ready_orders = req.enabled
    robot.cfg.save()
    dispatched = robot.try_dispatch_next_queued_order() if req.enabled else None
    return {"ok": True, "auto_dispatch_ready_orders": req.enabled, "dispatched": dispatched is not None}


# ------------------------------------------------------------------
# Phone / Tablet WebSockets: Camera Stream & Full Sensor Fusion
# ------------------------------------------------------------------
@app.websocket("/ws/camera")
async def ws_camera(ws: WebSocket):
    await ws.accept()
    logger.info("Phone/Tablet camera connected over WebSocket.")
    try:
        while True:
            data = await ws.receive_bytes()
            await asyncio.to_thread(robot.ingest_jpeg_frame, data)
            await ws.send_json({"ok": True, "detections": len(robot.latest_detections)})
    except WebSocketDisconnect:
        logger.info("Phone/Tablet camera disconnected.")
    except Exception as exc:
        logger.debug("Camera WebSocket closed: %s", exc)


@app.websocket("/ws/sensors")
async def ws_sensors(ws: WebSocket):
    """Receives 10 Hz IMU Gyroscope, Accelerometer, Battery, Torch & Mic telemetry from Phone/Tablet."""
    await ws.accept()
    logger.info("Phone/Tablet IMU & hardware sensors connected over WebSocket.")
    try:
        while True:
            payload = await ws.receive_json()
            reply = robot.ingest_phone_sensors(payload)
            await ws.send_json(reply)
    except WebSocketDisconnect:
        logger.info("Phone/Tablet sensor stream disconnected.")
    except Exception as exc:
        logger.debug("Sensor WebSocket closed: %s", exc)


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
        "Tap 'Activate All Phone/Tab Sensors' on Robot Screen",
        (26, 210),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.46,
        (180, 190, 210),
        1,
        cv2.LINE_AA,
    )
    _, buf = cv2.imencode(".jpg", img)
    return buf.tobytes()


@app.get("/api/video_feed")
async def api_video_feed():
    placeholder = _placeholder_jpeg()

    async def _gen():
        while True:
            frame = robot.latest_annotated_jpeg or placeholder
            yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + frame + b"\r\n"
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
        def _run_http():
            uvicorn.run(app, host=cfg.host, port=cfg.http_port, log_level="warning")

        threading.Thread(target=_run_http, daemon=True).start()
        logger.info("==========================================================")
        logger.info("🤖 WAITER ROBOT AI — FULL RESTAURANT SUITE READY!")
        logger.info("📱 Robot Head (All Phone/Tab Sensors): https://%s:%d", ip, cfg.https_port)
        logger.info("👨‍🍳 Kitchen Order & Queue Display     : http://%s:%d/kitchen", ip, cfg.http_port)
        logger.info("🍽️ Customer QR Table Menu            : http://%s:%d/menu?table=1", ip, cfg.http_port)
        logger.info("🖨️ Printable ArUco Markers           : http://%s:%d/markers", ip, cfg.http_port)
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
        uvicorn.run(app, host=cfg.host, port=cfg.http_port, log_level="info")


if __name__ == "__main__":
    main()
