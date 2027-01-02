"""FastAPI + WebSocket server for Siridevi Hotel Waiter Robot AI (Robot Siri + ArUco Vision).

Features:
  - 100% Hands-Free Voice Control on ALL pages (/, /menu, /kitchen) via POST /api/voice_audio
  - Guaranteed HD Male Robot Voice (si-LK-SameeraNeural @ -4Hz)
  - Full 56-Item Siridevi Hotel Menu with Food Photos (/static/foods/*) shown all at once
  - Tables 1..8 + Kitchen (ID 0) + Bar (ID 9) OpenCV ArUco 3D Pose + Full Phone/Tablet Sensor Suite
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import logging
from pathlib import Path
import os
import socket
import subprocess
import threading
from typing import List, Optional

# Raspberry Pi LAN networks often have broken IPv6 routes that stall aiohttp (edge-tts),
# urllib (SpeechRecognition si-LK), and httpx (Gemini). Prefer IPv4 (AF_INET) globally.
_orig_getaddrinfo = socket.getaddrinfo


def _ipv4_first_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    res = _orig_getaddrinfo(host, port, family, type, proto, flags)
    v4 = [r for r in res if r[0] == socket.AF_INET]
    return v4 if v4 else res


socket.getaddrinfo = _ipv4_first_getaddrinfo

import cv2
from fastapi import (
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
import numpy as np
from pydantic import BaseModel
import uvicorn

from config import BASE_DIR, MARKERS_DIR, SSL_CERT_FILE, SSL_KEY_FILE
from core.state_machine import WaiterRobotController
from vision.aruco_generator import generate_all_markers
from voice.voice_assistant import load_gemini_api_key, speech_queue, synthesize_male_robot_voice

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("waiter_robot.server")

WEB_DIR = BASE_DIR / "web"
STATIC_DIR = BASE_DIR / "static"

STATIC_DIR.mkdir(parents=True, exist_ok=True)
MARKERS_DIR.mkdir(parents=True, exist_ok=True)
generate_all_markers()

robot = WaiterRobotController()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    key = load_gemini_api_key()
    logger.info(
        "🍽️ Menu items loaded: %d | Gemini Voice Key: %s",
        len(robot.orders.menu),
        f"ACTIVE ({key[:8]}...)" if key else "Not set (using free SpeechRecognition + 56-item parser)",
    )
    robot.start()

    # Pre-warm welcome speech MP3s in background so very first phone tap plays in <10ms!
    import sys
    import threading as _th

    if "pytest" not in sys.modules:
        def _safe_warmup() -> None:
            try:
                speech_queue.synthesize_sentences(robot.teachings.welcome_si, "si")
            except Exception as exc:
                logger.debug("Welcome TTS warmup skipped: %s", exc)

        _th.Thread(target=_safe_warmup, daemon=True).start()
    yield
    robot.stop()


app = FastAPI(title="Robot Siri — Siridevi Hotel Full AI Waiter Suite", lifespan=lifespan)


@app.middleware("http")
async def disable_browser_stale_js_cache(request: Request, call_next):
    response = await call_next(request)
    p = request.url.path
    if p in ("/", "/admin", "/menu", "/kitchen", "/markers") or p.startswith("/static/") or p.startswith("/table/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
app.mount("/markers_static", StaticFiles(directory=str(MARKERS_DIR)), name="markers_static")


class VoiceRequest(BaseModel):
    transcript: str
    surface: str = "robot_head"
    table_id: int = 1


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


@app.get("/", response_class=HTMLResponse)
async def index_page():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/admin", response_class=HTMLResponse)
async def admin_page():
    return FileResponse(WEB_DIR / "admin.html")


@app.get("/menu", response_class=HTMLResponse)
@app.get("/table/{table_num}", response_class=HTMLResponse)
async def menu_page(table_num: Optional[int] = None):
    return FileResponse(WEB_DIR / "menu.html")


@app.get("/kitchen", response_class=HTMLResponse)
async def kitchen_page():
    return FileResponse(WEB_DIR / "kitchen.html")


@app.get("/markers", response_class=HTMLResponse)
@app.get("/qr", response_class=HTMLResponse)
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
    return await asyncio.to_thread(
        robot.handle_voice_interaction,
        None,
        "audio/webm",
        req.transcript,
        req.surface,
        req.table_id,
        [],
    )


@app.post("/api/voice_audio")
async def api_voice_audio(
    audio: Optional[UploadFile] = File(default=None),
    text_hint: str = Form(default=""),
    surface: str = Form(default="robot_head"),
    table_id: int = Form(default=1),
    cart: str = Form(default="[]"),
    manual_tap: str = Form(default="0"),
):
    """Hands-Free Multimodal Voice Endpoint used by /, /menu, and /kitchen."""
    audio_bytes = await audio.read() if audio is not None else None
    audio_mime = (audio.content_type if audio and audio.content_type else "audio/webm").split(";")[0].strip().lower()
    if audio_bytes:
        if audio_bytes[:4] == b"\x1a\x45\xdf\xa3":
            audio_mime = "audio/webm"
        elif b"ftyp" in audio_bytes[:16]:
            audio_mime = "audio/mp4"
        elif audio_bytes[:4] == b"OggS":
            audio_mime = "audio/ogg"
        elif audio_bytes[:4] == b"RIFF":
            audio_mime = "audio/wav"

    try:
        cart_list = json.loads(cart) if cart else []
    except Exception:
        cart_list = []

    return await asyncio.to_thread(
        robot.handle_voice_interaction,
        audio_bytes,
        audio_mime,
        text_hint,
        surface,
        table_id,
        cart_list,
        manual_tap == "1",
    )


@app.get("/api/voice_welcome")
@app.post("/api/voice_welcome")
async def api_voice_welcome():
    """Return clear, respectful Sri Lankan welcome greeting (editable via Admin Robot Teaching Mode)."""
    import base64

    welcome = robot.teachings.welcome_si
    segments, audio_bytes, mime, engine = await asyncio.to_thread(
        speech_queue.synthesize_sentences, welcome, "si"
    )
    if audio_bytes:
        robot.local_tts.play_bytes_async(audio_bytes, mime)
    return {
        "ok": True,
        "reply": welcome,
        "speech_segments": segments,
        "audio_b64": base64.b64encode(audio_bytes).decode("ascii") if audio_bytes else "",
        "audio_mime": mime,
        "voice_engine": engine,
    }


@app.post("/api/voice_barge_in")
async def api_voice_barge_in():
    """Clear pending TTS sentence queue (queue.queue.clear()) and signal threading.Event() stop flag on Barge-In."""
    gen = speech_queue.barge_in_stop()
    robot.local_tts.barge_in_stop()
    return {"ok": True, "generation": gen}


@app.get("/api/gemini_status")
async def api_gemini_status():
    from voice.voice_assistant import load_gemini_api_key

    return {"ok": True, "configured": bool(load_gemini_api_key()), "unrestricted_chat": True}


@app.post("/api/gemini_key")
async def api_gemini_key(request: Request):
    from voice.voice_assistant import save_gemini_api_key

    payload = await request.json()
    saved = save_gemini_api_key(str(payload.get("api_key") or ""))
    return {"ok": saved, "configured": saved}


@app.post("/api/chat_reset")
async def api_chat_reset():
    robot.chat_history.clear()
    return {"ok": True}


@app.post("/api/system/self_update")
async def api_system_self_update():
    """Pull latest code from GitHub (origin/main), clear stale TTS cache, and schedule systemd service restart on Raspberry Pi."""
    import subprocess
    import threading
    from config import BASE_DIR, TTS_CACHE_DIR

    proc = await asyncio.to_thread(
        subprocess.run,
        ["git", "-C", str(BASE_DIR), "pull", "--ff-only", "origin", "main"],
        capture_output=True,
        text=True,
        timeout=25,
        check=False,
    )
    out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    if TTS_CACHE_DIR.is_dir():
        for f in TTS_CACHE_DIR.glob("*"):
            try:
                if f.is_file():
                    f.unlink()
            except Exception:
                pass
    updated = proc.returncode == 0
    if updated and "Already up to date" not in out:
        threading.Timer(
            1.2,
            lambda: subprocess.run(
                ["sudo", "-n", "systemctl", "restart", "waiter-robot"],
                capture_output=True,
                check=False,
            ),
        ).start()
    return {"ok": updated, "output": out[:500]}


@app.get("/api/diagnostics")
async def api_diagnostics():
    """Return real-time end-to-end health of Camera Vision, Path/Obstacle Radar, Voice/Gemini AI, Menu, and ESP32."""
    import time as _t
    from voice.voice_assistant import load_gemini_api_key

    now_m = _t.monotonic()
    cam_live = bool(robot._last_real_frame_ts > 0 and (now_m - robot._last_real_frame_ts) <= 6.0)
    return {
        "ok": True,
        "state": robot.state.value,
        "autonomous_mode": robot.autonomous_mode,
        "path_cruise_active": robot._path_cruise_active,
        "camera_live": cam_live,
        "camera_backend": robot.active_camera_backend,
        "fps": robot.fps,
        "guest_detected": robot.guest_detected,
        "guest_count": robot.guest_count if robot.guest_detected else 0,
        "path_center_x": float(robot.latest_scene_info.get("path_center_x", 0.0)),
        "visual_obstacle_ahead": bool(robot.latest_scene_info.get("visual_obstacle_ahead", False)),
        "preferred_dir": str(robot.latest_scene_info.get("preferred_dir", "right")),
        "gemini_configured": bool(load_gemini_api_key()),
        "menu_count": len(robot.orders.menu),
        "esp32": robot.motors.esp32.status(),
    }


@app.post("/api/camera_frame")
async def api_camera_frame(request: Request):
    """HTTP JPEG frame ingestion fallback (100% immune to wss:// self-signed cert blocks on Android Chrome)."""
    raw = await request.body()
    if raw:
        await asyncio.to_thread(robot.ingest_jpeg_frame, raw)
    sc = robot.latest_scene_info
    return {
        "ok": True,
        "detections": robot.latest_detections,
        "fps": robot.fps,
        "guest_detected": robot.guest_detected,
        "guest_count": robot.guest_count if robot.guest_detected else 0,
        "guest_x": robot.guest_x_norm,
        "guest_y": robot.guest_y_norm,
        "guest_box": robot.guest_box if robot.guest_detected else None,
        "guest_shirt_color_si": robot.guest_shirt_color_si if robot.guest_detected else "",
        "path_center_x": float(sc.get("path_center_x", 0.0)),
        "visual_obstacle_ahead": bool(sc.get("visual_obstacle_ahead", False)),
        "preferred_dir": str(sc.get("preferred_dir", "right")),
        "left_clear_pct": float(sc.get("left_clear_pct", 100.0)),
        "center_clear_pct": float(sc.get("center_clear_pct", 100.0)),
        "right_clear_pct": float(sc.get("right_clear_pct", 100.0)),
        "recommend_torch": bool(sc.get("low_light", False)),
    }


@app.get("/api/camera_latest.jpg")
async def api_camera_latest_jpg():
    frame = robot.latest_annotated_jpeg or _placeholder_jpeg()
    return Response(content=frame, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.post("/api/sensors")
async def api_sensors_http(request: Request):
    """HTTP sensor telemetry fallback when wss:// WebSocket is blocked by self-signed SSL."""
    payload = await request.json()
    return robot.ingest_phone_sensors(payload)


@app.post("/api/camera_source")
async def api_camera_source(req: CameraSourceRequest):
    robot.cfg.vision.camera_source = req.source.strip()
    robot.cfg.save()
    return {"ok": True, "camera_source": robot.cfg.vision.camera_source}


@app.post("/api/calibrate/capture")
async def api_calibrate_capture():
    frame = robot.latest_raw_bgr
    if frame is None:
        return {"ok": False, "message": "කැමරා රූපයක් තවම ලැබී නැත."}
    found, _ = robot.calibrator.add_frame(frame)
    count = len(robot.calibrator.img_points)
    if found:
        return {"ok": True, "samples": count, "message": f"Chessboard හඳුනාගත්තා! සාම්පල ගණන: {count}."}
    return {"ok": False, "samples": count, "message": "Chessboard කොටු පැහැදිලිව පෙනුණේ නැත."}


@app.post("/api/calibrate/solve")
async def api_calibrate_solve():
    try:
        res = robot.calibrator.calibrate_and_save()
        robot.detector.reload_calibration()
        return {"ok": True, **res, "message": f"Camera Calibration සාර්ථකයි! (RMS: {res['rms_error']})"}
    except Exception as exc:
        return {"ok": False, "message": str(exc)}


@app.get("/api/tts")
async def api_tts(text: str = Query(..., max_length=1500)):
    audio_bytes, mime, _ = await asyncio.to_thread(synthesize_male_robot_voice, text, "si")
    if not audio_bytes:
        return Response(status_code=204)
    return Response(content=audio_bytes, media_type=mime)


@app.post("/api/tts_segment")
async def api_tts_segment(request: Request):
    """Synthesize a single spoken category/sentence without cancelling active Barge-In queue (prefetch-safe)."""
    import base64

    body = await request.json()
    text = str(body.get("text") or "").strip()[:1500]
    if not text:
        return {"ok": False, "audio_b64": "", "audio_mime": "audio/mpeg"}
    audio_bytes, mime, eng = await asyncio.to_thread(synthesize_male_robot_voice, text, "si")
    return {
        "ok": bool(audio_bytes),
        "text": text,
        "words": [w for w in text.split() if w],
        "audio_b64": base64.b64encode(audio_bytes).decode("ascii") if audio_bytes else "",
        "audio_mime": mime,
        "voice_engine": eng,
    }


@app.get("/api/menu")
async def api_menu():
    return {
        "ok": True,
        "count": len(robot.orders.menu),
        "menu": robot.orders.menu,
        "categories": robot.orders.get_categorized_menu(),
    }


@app.get("/api/tables")
async def api_tables():
    return {"ok": True, **robot.orders.get_table_availability()}


@app.post("/api/tables/{table_id}/occupancy")
async def api_set_table_occupancy(table_id: int, request: Request):
    body = await request.json()
    occupied = bool(body.get("occupied", False))
    try:
        avail = robot.orders.set_table_occupied(table_id, occupied)
        return {"ok": True, **avail}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/autonomy")
async def api_get_autonomy():
    return {
        "ok": True,
        "autonomous_mode": robot.autonomous_mode,
        "auto_kitchen_prep_sec": robot.auto_kitchen_prep_sec,
        "current_station_id": robot.current_station_id,
    }


@app.post("/api/autonomy")
async def api_set_autonomy(request: Request):
    body = await request.json()
    enabled = bool(body.get("autonomous_mode", True))
    prep_sec = body.get("auto_kitchen_prep_sec")
    return robot.set_autonomous_mode(
        enabled=enabled,
        auto_kitchen_prep_sec=float(prep_sec) if prep_sec is not None else None,
    )


@app.get("/api/orders")
async def api_list_orders(active_only: bool = False):
    return {
        "ok": True,
        "orders": robot.orders.list_orders(active_only=active_only),
        "queue": robot.orders.queue_summary(),
        "table_availability": robot.orders.get_table_availability(),
    }


@app.post("/api/orders")
async def api_create_order(req: CreateOrderRequest):
    try:
        raw_items = [i.model_dump(exclude_none=True) for i in req.items]
        with robot._lock:
            order = robot.orders.create_order(
                table_id=req.table_id,
                items=raw_items,
                note=req.note,
                source="qr_menu",
                mark_ready=req.auto_dispatch,
            )
            robot._log_event(f"🧾 New Order #{order['order_id']} -> Table {req.table_id}")
            dispatched = robot.try_dispatch_next_queued_order() if req.auto_dispatch else None
        return {"ok": True, "order": order, "dispatched": dispatched is not None}
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/webhook/order")
async def api_webhook_order(
    req: CreateOrderRequest,
    x_webhook_secret: Optional[str] = Header(default=None),
):
    if robot.cfg.webhook_secret and x_webhook_secret != robot.cfg.webhook_secret:
        raise HTTPException(status_code=401, detail="Invalid webhook secret")
    try:
        raw_items = [i.model_dump(exclude_none=True) for i in req.items]
        with robot._lock:
            order = robot.orders.create_order(
                table_id=req.table_id,
                items=raw_items,
                note=req.note,
                source="webhook",
                mark_ready=req.auto_dispatch,
            )
            dispatched = robot.try_dispatch_next_queued_order() if req.auto_dispatch else None
            cur_state = robot.state.value
        return {
            "ok": True,
            "order": order,
            "dispatched_immediately": dispatched is not None,
            "robot_state": cur_state,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/orders/{order_id}/status")
async def api_update_order_status(order_id: int, req: OrderStatusRequest):
    updated = robot.orders.update_status(order_id, req.status)
    if updated is None:
        raise HTTPException(status_code=404, detail="Order not found")
    dispatched = robot.try_dispatch_next_queued_order() if req.status == "READY_FOR_ROBOT" else None
    return {"ok": True, "order": updated, "dispatched": dispatched is not None}


@app.post("/api/orders/auto_dispatch")
async def api_toggle_auto_dispatch(req: AutoDispatchToggleRequest):
    robot.cfg.auto_dispatch_ready_orders = req.enabled
    robot.cfg.save()
    dispatched = robot.try_dispatch_next_queued_order() if req.enabled else None
    return {"ok": True, "auto_dispatch_ready_orders": req.enabled, "dispatched": dispatched is not None}


@app.websocket("/ws/camera")
async def ws_camera(ws: WebSocket):
    await ws.accept()
    try:
        while True:
            data = await ws.receive_bytes()
            await asyncio.to_thread(robot.ingest_jpeg_frame, data)
            sc = robot.latest_scene_info
            await ws.send_json(
                {
                    "ok": True,
                    "detections": len(robot.latest_detections),
                    "guest_detected": robot.guest_detected,
                    "guest_count": robot.guest_count if robot.guest_detected else 0,
                    "guest_x": robot.guest_x_norm,
                    "guest_y": robot.guest_y_norm,
                    "guest_box": robot.guest_box if robot.guest_detected else None,
                    "guest_shirt_color_si": robot.guest_shirt_color_si if robot.guest_detected else "",
                    "path_center_x": float(sc.get("path_center_x", 0.0)),
                    "visual_obstacle_ahead": bool(sc.get("visual_obstacle_ahead", False)),
                    "preferred_dir": str(sc.get("preferred_dir", "right")),
                    "left_clear_pct": float(sc.get("left_clear_pct", 100.0)),
                    "center_clear_pct": float(sc.get("center_clear_pct", 100.0)),
                    "right_clear_pct": float(sc.get("right_clear_pct", 100.0)),
                    "recommend_torch": bool(sc.get("low_light", False)),
                }
            )
    except WebSocketDisconnect:
        pass
    except Exception:
        pass


@app.websocket("/ws/sensors")
async def ws_sensors(ws: WebSocket):
    await ws.accept()
    try:
        while True:
            payload = await ws.receive_json()
            reply = robot.ingest_phone_sensors(payload)
            await ws.send_json(reply)
    except WebSocketDisconnect:
        pass
    except Exception:
        pass


def _placeholder_jpeg() -> bytes:
    img = np.zeros((360, 480, 3), dtype=np.uint8)
    img[:] = (22, 28, 48)
    cv2.putText(
        img,
        "Waiting for Phone / Tablet Camera...",
        (42, 175),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.68,
        (0, 229, 255),
        2,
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


@app.post("/api/nav/sensor")
async def api_esp32_nav_sensor(request: Request):
    """Ingest 3-zone HC-SR04 telemetry posted by robot_siri_esp32.ino over Wi-Fi and auto-learn ESP32 IP."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    client_ip = (request.client.host if request.client else "") or ""
    robot.motors.esp32.ingest_telemetry(body if isinstance(body, dict) else {}, source_ip=client_ip)
    return {
        "ok": True,
        "esp32_ip": robot.motors.esp32.esp32_ip,
        "cmd": robot.motors.esp32.last_cmd,
        "speed": robot.motors.esp32.last_speed,
    }


@app.post("/api/autopilot/pickup_done")
async def api_esp32_tray_pickup_done(request: Request):
    """Triggered automatically over Wi-Fi when ESP32 tray IR/microswitch detects customer picked up plate."""
    client_ip = (request.client.host if request.client else "") or ""
    if client_ip and client_ip not in ("127.0.0.1", "::1"):
        robot.motors.set_esp32_ip(client_ip, mark_seen=True)
    return robot.confirm_order_picked_up(announce=True)


@app.post("/api/battery")
async def api_esp32_battery(request: Request):
    """Ingest 12V robot chassis battery voltage from ESP32 ADC over Wi-Fi."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    client_ip = (request.client.host if request.client else "") or ""
    robot.motors.esp32.ingest_telemetry(body if isinstance(body, dict) else {}, source_ip=client_ip)
    return {"ok": True, "robot_battery_v": robot.motors.esp32.robot_battery_v}


@app.get("/api/esp32/status")
async def api_esp32_status(discover: bool = False):
    """Return live 24/7 ESP32 Wi-Fi bridge status, or scan same Wi-Fi subnet when ?discover=true."""
    if discover:
        await asyncio.to_thread(robot.motors.esp32.discover_on_wifi_now, True)
    return {"ok": True, **robot.motors.esp32.status()}


@app.post("/api/esp32")
async def api_set_esp32(request: Request):
    body = await request.json()
    ip = str(body.get("esp32_ip") or "").strip()
    if ip.lower() in ("auto", "scan", "discover"):
        found = await asyncio.to_thread(robot.motors.esp32.discover_on_wifi_now, True)
        robot.cfg.save()
        return {"ok": True, "discovered": bool(found), **robot.motors.esp32.status()}
    cleaned = robot.motors.set_esp32_ip(ip, mark_seen=False)
    robot.cfg.tb6612.esp32_ip = cleaned
    robot.cfg.save()
    if not cleaned:
        found = await asyncio.to_thread(robot.motors.esp32.discover_on_wifi_now, True)
        if found:
            robot.cfg.tb6612.esp32_ip = found
            robot.cfg.save()
    return {"ok": True, **robot.motors.esp32.status()}


@app.post("/api/esp32/command")
async def api_esp32_command(request: Request):
    """Execute any direct motor or auxiliary command from Raspberry Pi brain on ESP32 over Wi-Fi."""
    body = await request.json()
    cmd = str(body.get("cmd") or body.get("action") or "").strip().lower()
    speed = body.get("speed", "")
    duration_sec = float(body.get("duration_sec") or 0.0)

    if cmd == "pulse_test":
        robot.manual_drive("left", 0.45)
        await asyncio.sleep(0.45)
        robot.manual_drive("right", 0.45)
        await asyncio.sleep(0.45)
        robot.manual_drive("stop", 0.0)
        return {"ok": True, "tested": "left_right_stop", **robot.motors.esp32.status()}

    res = await asyncio.to_thread(robot.motors.esp32.send_custom_command, cmd, speed)
    if duration_sec > 0 and cmd in ("forward", "backward", "left", "right"):
        threading.Timer(min(10.0, duration_sec), lambda: robot.motors.stop()).start()
    return {**res, "esp32": robot.motors.esp32.status()}


@app.get("/api/wifi/status")
async def api_wifi_status():
    from hardware.wifi_manager import get_wifi_status

    return await asyncio.to_thread(get_wifi_status)


@app.get("/api/wifi/scan")
async def api_wifi_scan():
    from hardware.wifi_manager import scan_wifi_networks

    nets = await asyncio.to_thread(scan_wifi_networks)
    return {"ok": True, "networks": nets}


@app.post("/api/wifi/connect")
async def api_wifi_connect(request: Request):
    from hardware.wifi_manager import configure_phone_hotspot

    body = await request.json()
    ssid = str(body.get("ssid") or "").strip()
    password = str(body.get("password") or "").strip()
    return await asyncio.to_thread(configure_phone_hotspot, ssid, password)


@app.post("/api/wifi/reconnect")
async def api_wifi_reconnect():
    from hardware.wifi_manager import trigger_fast_reconnect

    return await asyncio.to_thread(trigger_fast_reconnect)


# ------------------------------------------------------------------
# Admin Menu Management (Names, Categories, Food Photos, Prices)
# ------------------------------------------------------------------
@app.get("/api/admin/menu")
async def api_admin_list_menu():
    from orders.order_manager import CATEGORY_DISPLAY_ORDER, CATEGORY_META_SI

    return {
        "ok": True,
        "items": robot.orders.list_admin_menu(),
        "categories": robot.orders.get_categorized_menu(),
        "category_options": [
            {"key": k, "title_si": CATEGORY_META_SI.get(k, {}).get("title_si", k), "icon": CATEGORY_META_SI.get(k, {}).get("icon", "🍽️")}
            for k in CATEGORY_DISPLAY_ORDER
        ],
    }


@app.post("/api/admin/menu/item")
async def api_admin_upsert_menu_item(request: Request):
    body = await request.json()
    try:
        saved = robot.orders.upsert_menu_item(body if isinstance(body, dict) else {})
        robot._log_event(f"🍽️ [Admin Menu] Updated '{saved['name_si']}' (රු.{saved['price_lkr']})")
        return {"ok": True, "item": saved, "count": len(robot.orders.menu)}
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}


@app.delete("/api/admin/menu/item/{item_id}")
async def api_admin_delete_menu_item(item_id: str):
    removed = robot.orders.delete_menu_item(item_id)
    if removed:
        robot._log_event(f"🗑️ [Admin Menu] Removed item '{item_id}'")
    return {"ok": removed, "count": len(robot.orders.menu)}


@app.post("/api/admin/menu/photo")
async def api_admin_upload_menu_photo(photo: UploadFile = File(...)):
    import re as _re
    import time as _time

    raw_bytes = await photo.read()
    if not raw_bytes or len(raw_bytes) > 12 * 1024 * 1024:
        return {"ok": False, "error": "ඡායාරූප ගොනුව හිස් හෝ විශාල වැඩියි (උපරිම 12MB)."}

    orig_name = Path(photo.filename or "food.jpg").name
    ext = Path(orig_name).suffix.lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".svg"):
        ext = ".jpg"
    stem = _re.sub(r"[^a-z0-9]+", "_", Path(orig_name).stem.lower()).strip("_")[:24] or "food"
    fname = f"{stem}_{int(_time.time() * 1000)}{ext}"
    foods_dir = STATIC_DIR / "foods"
    foods_dir.mkdir(parents=True, exist_ok=True)
    out_path = foods_dir / fname

    # Resize large camera photos cleanly with OpenCV so mobile menus load instantaneously
    if ext in (".jpg", ".jpeg", ".png", ".webp"):
        arr = np.frombuffer(raw_bytes, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is not None:
            h, w = img.shape[:2]
            if max(h, w) > 720:
                scale = 720.0 / max(h, w)
                img = cv2.resize(img, (int(w * scale), int(h * scale)))
            fname = f"{stem}_{int(_time.time() * 1000)}.jpg"
            out_path = foods_dir / fname
            _, jpg_buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 86])
            out_path.write_bytes(jpg_buf.tobytes())
        else:
            out_path.write_bytes(raw_bytes)
    else:
        out_path.write_bytes(raw_bytes)

    return {"ok": True, "photo_url": f"/static/foods/{fname}"}


# ------------------------------------------------------------------
# Admin Robot Teaching Mode (Custom Q&A, Welcome Speech, Taught Routes)
# ------------------------------------------------------------------
@app.get("/api/admin/teachings")
async def api_admin_get_teachings():
    return robot.teachings.get_all()


@app.post("/api/admin/teachings/welcome")
async def api_admin_set_welcome(request: Request):
    body = await request.json()
    saved = robot.teachings.set_welcome_greeting(str(body.get("welcome_si") or ""))
    robot._log_event("🎓 [Teaching Mode] Updated welcome greeting")
    return {"ok": True, "welcome_si": saved}


@app.post("/api/admin/teachings/qa")
async def api_admin_upsert_qa(request: Request):
    body = await request.json()
    try:
        rule_id = body.get("id")
        tbl = body.get("target_table")
        saved = robot.teachings.upsert_qa_rule(
            trigger=str(body.get("trigger") or ""),
            answer_si=str(body.get("answer_si") or ""),
            action=str(body.get("action") or "NONE"),
            target_table=int(tbl) if (tbl is not None and str(tbl).strip().isdigit()) else None,
            rule_id=int(rule_id) if (rule_id is not None and str(rule_id).strip().isdigit()) else None,
            enabled=bool(body.get("enabled", True)),
        )
        robot._log_event(f"🎓 [Teaching Mode] Saved Q&A rule #{saved['id']}: '{saved['trigger']}'")
        return {"ok": True, "rule": saved}
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}


@app.delete("/api/admin/teachings/qa/{rule_id}")
async def api_admin_delete_qa(rule_id: int):
    ok = robot.teachings.delete_qa_rule(rule_id)
    return {"ok": ok}


@app.post("/api/admin/teachings/route")
async def api_admin_save_route(request: Request):
    body = await request.json()
    try:
        station_id = int(body.get("station_id") or 1)
        name_si = str(body.get("name_si") or f"මේස අංක {station_id}")
        steps = list(body.get("steps") or [])
        saved = robot.teachings.save_taught_route(station_id=station_id, name_si=name_si, steps=steps)
        robot._log_event(f"🎓 [Teaching Mode] Saved route for {saved['name_si']} ({len(saved['steps'])} steps)")
        return {"ok": True, "route": saved}
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/admin/teachings/route/{station_id}/replay")
async def api_admin_replay_route(station_id: int):
    route = robot.teachings.replay_route_async(
        station_id,
        lambda d, spd: robot.manual_drive(d, spd, cancel_timer=False),
        lambda: robot.state.value == "EMERGENCY_STOP",
    )
    if not route:
        return {"ok": False, "error": "මෙම ස්ථානය සඳහා පුහුණු කළ ගමන් මාර්ගයක් තවම සුරැකී නැත."}
    robot._log_event(f"▶️ [Teaching Mode] Replaying taught route -> {route['name_si']}")
    return {"ok": True, "route": route}


@app.delete("/api/admin/teachings/route/{station_id}")
async def api_admin_delete_route(station_id: int):
    return {"ok": robot.teachings.delete_taught_route(station_id)}


def ensure_self_signed_ssl(cert_path: Path = SSL_CERT_FILE, key_path: Path = SSL_KEY_FILE) -> bool:
    if cert_path.is_file() and key_path.is_file() and os.access(cert_path, os.R_OK) and os.access(key_path, os.R_OK):
        return True
    cert_path.parent.mkdir(parents=True, exist_ok=True)
    ip = get_local_ip()
    for extra in (
        ["-addext", f"subjectAltName=IP:{ip},DNS:waiter-robot.local,DNS:localhost"],
        [],
    ):
        try:
            subprocess.run(
                [
                    "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-keyout", str(key_path), "-out", str(cert_path), "-days", "825",
                    "-subj", f"/CN={ip}",
                    *extra,
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except Exception:
            continue
    return False


def _free_occupied_ports(ports: list[int]) -> None:
    """If an older app.py or systemd service is still holding 8443/8080/5480, free it cleanly before uvicorn binds."""
    import signal as _sig
    import time as _time

    my_pid = os.getpid()
    in_use: list[int] = []
    for p in ports:
        if not p:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.25)
            if s.connect_ex(("127.0.0.1", int(p))) == 0:
                in_use.append(int(p))
    if not in_use:
        return

    logger.info("♻️ Releasing previously running server on ports %s so fresh Robot Siri takes over...", in_use)
    if not os.environ.get("INVOCATION_ID"):
        subprocess.run(
            ["sudo", "-n", "systemctl", "stop", "waiter-robot.service", "robot-siri-live.service"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    for p in in_use:
        try:
            res = subprocess.run(
                ["fuser", f"{p}/tcp"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            raw_pids = (res.stdout or "") + " " + (res.stderr or "")
            for tok in raw_pids.replace(":", " ").split():
                if tok.isdigit() and int(tok) != my_pid:
                    try:
                        os.kill(int(tok), _sig.SIGKILL)
                    except Exception:
                        pass
        except Exception:
            pass
    _time.sleep(0.55)


def main() -> None:
    cfg = robot.cfg
    _free_occupied_ports([cfg.https_port, cfg.http_port, cfg.esp32_mirror_port])
    ip = get_local_ip()
    has_ssl = ensure_self_signed_ssl()

    # Always open legacy port 5480 mirror so existing flashed robot_siri_esp32.ino (PI_HTTP_PORT=5480) connects immediately!
    if cfg.esp32_mirror_port and cfg.esp32_mirror_port not in (cfg.http_port, cfg.https_port):
        def _run_esp32_mirror():
            try:
                uvicorn.run(app, host=cfg.host, port=cfg.esp32_mirror_port, log_level="warning", lifespan="off")
            except Exception as exc:
                logger.warning("ESP32 mirror port %d unavailable (%s)", cfg.esp32_mirror_port, exc)

        threading.Thread(target=_run_esp32_mirror, name="esp32-port-5480", daemon=True).start()

    if has_ssl:
        def _run_http():
            try:
                uvicorn.run(app, host=cfg.host, port=cfg.http_port, log_level="warning", lifespan="off")
            except Exception as exc:
                logger.warning("HTTP mirror port %d unavailable (%s); HTTPS %d remains active.", cfg.http_port, exc, cfg.https_port)

        threading.Thread(target=_run_http, name="http-port-8080", daemon=True).start()
        logger.info("==========================================================")
        logger.info("🤖 ROBOT SIRI — SIRIDEVI HOTEL FULL AI + ESP32 WIFI SUITE READY!")
        logger.info("📱 Phone Face (Voice + Mic + Cam): https://%s:%d", ip, cfg.https_port)
        logger.info("⚡ ESP32 Wi-Fi Link (24/7 Service): UDP :%d + HTTP :%d/:%d", cfg.tb6612.esp32_udp_port, cfg.http_port, cfg.esp32_mirror_port)
        logger.info("🍽️ All 56 Foods Voice Menu      : https://%s:%d/menu?table=1", ip, cfg.https_port)
        logger.info("👨‍🍳 Kitchen Voice KDS            : https://%s:%d/kitchen", ip, cfg.https_port)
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
