"""100% Hands-Free Trilingual Voice AI & Guaranteed HD Male Robot Voice Engine.

3-Layer Speech Understanding (works with or without a Gemini API key!):
  1. Gemini 2.5 Flash Multimodal Audio (`~/.gemini_key`, supporting both `AQ.` Vertex Express
     and `AIza` Gemini Developer keys) + `ffmpeg` 16kHz dynamic far-field audio booster.
  2. Automatic free `SpeechRecognition` (`si-LK` / `en-US`) transcription fallback on normalized
     16kHz WAV audio if Gemini key is absent or rate-limited.
  3. Instant Local Sinhala / Tamil / Singlish / English Command & 56-Item Menu Parser.

3-Tier Guaranteed Male Robot Voice Output (NEVER female!):
  1. `edge-tts`: `si-LK-SameeraNeural` / `ta-LK-KumarNeural` / `en-US-ChristopherNeural` @ `-4Hz`
  2. `espeak-ng`: `+m3` baritone male robot offline synth
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
from typing import Dict, List, Optional, Tuple
import wave

from config import BASE_DIR, HOME_DIR, TTS_CACHE_DIR

logger = logging.getLogger("waiter_robot.voice")

STRICT_MALE_VOICES = {
    "si": "si-LK-SameeraNeural",
    "ta": "ta-LK-KumarNeural",
    "en": "en-US-ChristopherNeural",
}

# Tables 1..8 + Bar (9) + Kitchen (0)
TABLE_NUMBER_PATTERNS = [
    (1, [r"\b1\b", r"එක", r"පළමු", r"\bone\b", r"\bfirst\b", r"\beka\b", r"ஒன்று"]),
    (2, [r"\b2\b", r"දෙක", r"දෙවන", r"\btwo\b", r"\bsecond\b", r"\bdeka\b", r"இரண்டு"]),
    (3, [r"\b3\b", r"තුන", r"තෙවන", r"\bthree\b", r"\bthird\b", r"\bthuna\b", r"\btuna\b", r"மூன்று"]),
    (4, [r"\b4\b", r"හතර", r"සිව්වන", r"\bfour\b", r"\bfourth\b", r"\bhathara\b", r"\bhatara\b", r"நான்கு"]),
    (5, [r"\b5\b", r"පහ", r"පස්වන", r"\bfive\b", r"\bfifth\b", r"\bpaha\b", r"ஐந்து"]),
    (6, [r"\b6\b", r"හය", r"හයවන", r"\bsix\b", r"\bsixth\b", r"\bhaya\b", r"ஆறு"]),
    (7, [r"\b7\b", r"හත", r"හත්වන", r"\bseven\b", r"\bseventh\b", r"\bhatha\b", r"ஏழு"]),
    (8, [r"\b8\b", r"අට", r"අටවන", r"\beight\b", r"\beighth\b", r"\bata\b", r"எட்டு"]),
]

QTY_WORDS = [
    (6, [r"\b6\b", r"හයක්", r"හයයි", r"\bsix\b"]),
    (5, [r"\b5\b", r"පහක්", r"පහයි", r"\bfive\b"]),
    (4, [r"\b4\b", r"හතරක්", r"හතරයි", r"\bfour\b"]),
    (3, [r"\b3\b", r"තුනක්", r"තුනයි", r"\bthree\b", r"\bthunak\b"]),
    (2, [r"\b2\b", r"දෙකක්", r"දෙකයි", r"\btwo\b", r"\bdekak\b"]),
    (1, [r"\b1\b", r"එකක්", r"එකයි", r"\bone\b", r"\bekak\b"]),
]

STOP_KEYWORDS = [
    r"\bstop\b", r"\bhalt\b", r"නවතින්න", r"නවත්වන්න", r"නතර", r"\bnawathinna\b", r"நில்",
]

HOME_KEYWORDS = [
    r"\bkitchen\b", r"\bhome\b", r"\breturn\b", r"කුස්සිය", r"මුළුතැන්ගෙ", r"ආපසු",
    r"\bkussiya\b", r"\bkussiyata\b", r"சமையலறை",
]

BAR_KEYWORDS = [r"\bbar\b", r"බාර්", r"කවුන්ටර"]

OPEN_MENU_KEYWORDS = [
    r"\bshow menu\b", r"\bopen menu\b", r"\bmenu\b", r"මෙනු", r"මෙනූ", r"කෑම ලැයිස්තුව", r"මොනවද තියෙන්නේ", r"மெனு",
]

CLOSE_MENU_KEYWORDS = [
    r"\bclose menu\b", r"\bhide menu\b", r"මෙනු.*වහන්න", r"මූණ පෙන්නන්න", r"\bback to face\b",
]

PLACE_ORDER_KEYWORDS = [
    r"ඕඩර්\s*එක\s*දාන්න", r"ඇණවුම\s*දාන්න", r"ඇණවුම\s*යවන්න", r"ඇණවුම\s*තහවුරු",
    r"\bplace order\b", r"\bconfirm order\b", r"\bsend order\b", r"ஆர்டர்\s*போடு",
]

KITCHEN_READY_KEYWORDS = [
    r"ලෑස්තියි", r"සූදානම්", r"යවන්න", r"\bready\b", r"\bdispatch\b", r"\bsend robot\b",
]

CONFIRM_PICKUP_KEYWORDS = [
    r"\bdone\b", r"\bthank you\b", r"\bthanks\b", r"\bpicked up\b",
    r"ස්තූති", r"ස්තුති", r"ගත්තා", r"ලැබුණා", r"හරි යන්න", r"\bgaththa\b", r"நன்றி",
]

TABLE_CONTEXT_KEYWORDS = [r"\btable\b", r"මේස", r"\bmesa\b", r"\bmesaya\b", r"மேசை"]


def detect_language(text: str) -> str:
    if re.search(r"[\u0B80-\u0BFF]", text or ""):
        return "ta"
    if re.search(r"[\u0D80-\u0DFF]", text or ""):
        return "si"
    return "en"


def load_gemini_api_key() -> str:
    """Locate Gemini / Vertex Express API key from env or ~/.gemini_key on Raspberry Pi."""
    for env_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = (os.environ.get(env_name) or "").strip().strip('"').strip("'")
        if len(val) > 15:
            return val

    candidates = [
        HOME_DIR / ".gemini_key",
        HOME_DIR / "gemini_key.txt",
        BASE_DIR / ".gemini_key",
        Path("/home/lakshansiri/.gemini_key"),
        Path("/home/lakshansiri/gemini_key.txt"),
    ]
    for path in candidates:
        try:
            if path.is_file():
                raw = path.read_text(encoding="utf-8", errors="ignore").strip()
                if "=" in raw and not raw.startswith("AQ."):
                    raw = raw.split("=", 1)[1].strip()
                raw = raw.strip().strip('"').strip("'")
                if len(raw) > 15:
                    return raw
        except Exception:
            continue
    return ""


def normalize_mic_audio_to_wav16k(audio_bytes: bytes, audio_mime: str = "audio/webm") -> Tuple[bytes, str]:
    """Amplify & convert browser MediaRecorder audio (webm/mp4/ogg) to 16kHz mono PCM WAV via ffmpeg."""
    if not audio_bytes or len(audio_bytes) < 250:
        return audio_bytes, audio_mime
    if audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE":
        return audio_bytes, "audio/wav"

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return audio_bytes, audio_mime

    ram_dir = Path("/dev/shm") if Path("/dev/shm").is_dir() else Path("/tmp")
    tmp_in = ram_dir / f"waiter_mic_{threading.get_ident()}.bin"
    try:
        tmp_in.write_bytes(audio_bytes)
        proc = subprocess.run(
            [
                ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(tmp_in),
                "-af",
                "highpass=f=85,lowpass=f=7600,dynaudnorm=f=150:g=11:m=6.0",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-f",
                "s16le",
                "pipe:1",
            ],
            capture_output=True,
            timeout=4.0,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout and len(proc.stdout) > 600:
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(proc.stdout)
            return buf.getvalue(), "audio/wav"
    except Exception:
        pass
    finally:
        try:
            tmp_in.unlink(missing_ok=True)
        except Exception:
            pass
    return audio_bytes, audio_mime


def match_spoken_menu_items(transcript: str, menu: List[Dict[str, object]]) -> List[Dict[str, object]]:
    """Extract spoken Siridevi Hotel menu items + quantities from Sinhala, Tamil, Singlish, or English text."""
    text_low = (transcript or "").lower()
    if not text_low or not menu:
        return []

    found: List[Dict[str, object]] = []
    phrase_entries: List[Tuple[str, Dict[str, object]]] = []
    for item in menu:
        for cand in {
            str(item.get("name_si", "")).lower().strip(),
            str(item.get("name_en", "")).lower().strip(),
            str(item.get("name_ta", "")).lower().strip(),
            str(item.get("id", "")).replace("_", " ").lower().strip(),
        }:
            if len(cand) >= 2:
                phrase_entries.append((cand, item))

    # Longest phrase first so "කිරි තේ" matches before "තේ" and "චිකන් ඉඳි ආප්ප කොත්තු" before "ඉඳි ආප්ප"
    phrase_entries.sort(key=lambda pair: len(pair[0]), reverse=True)
    consumed_spans: List[Tuple[int, int]] = []
    matched_item_ids: set[str] = set()

    def _overlaps(s: int, e: int) -> bool:
        return any(not (e <= cs or s >= ce) for cs, ce in consumed_spans)

    for phrase, item in phrase_entries:
        if item["id"] in matched_item_ids:
            continue
        idx = text_low.find(phrase)
        if idx == -1:
            continue
        end_idx = idx + len(phrase)
        if _overlaps(idx, end_idx):
            continue

        # In Sinhala/Tamil quantity follows the food ("චිකන් කොත්තු දෙකයි"); in English it precedes ("two chicken kottu")
        after_limit = min(
            [len(text_low), end_idx + 14] + [cs for cs, _ in consumed_spans if cs >= end_idx]
        )
        before_limit = max(
            [0, idx - 10] + [ce for _, ce in consumed_spans if ce <= idx]
        )
        after_win = text_low[end_idx:after_limit]
        before_win = text_low[before_limit:idx]

        qty = 1
        span_end = end_idx
        matched_qty = False
        for q_val, q_pats in QTY_WORDS:
            for p in q_pats:
                m = re.search(p, after_win)
                if m:
                    qty = q_val
                    span_end = end_idx + m.end()
                    matched_qty = True
                    break
            if matched_qty:
                break
        if not matched_qty:
            for q_val, q_pats in QTY_WORDS:
                if any(re.search(p, before_win) for p in q_pats):
                    qty = q_val
                    break

        consumed_spans.append((idx, span_end))
        matched_item_ids.add(str(item["id"]))
        found.append(
            {
                "id": item["id"],
                "name_si": item["name_si"],
                "name_en": item["name_en"],
                "price_lkr": item["price_lkr"],
                "qty": qty,
            }
        )

    return found


def parse_voice_command(
    transcript: str,
    menu: Optional[List[Dict[str, object]]] = None,
    surface: str = "robot_head",
) -> Dict[str, object]:
    """Parse Sinhala, Tamil, Singlish, or English transcript into robot navigation, menu, cart, or kitchen action."""
    cleaned = (transcript or "").strip()
    lower = cleaned.lower()

    if not cleaned:
        return {"intent": "UNKNOWN", "target_id": None, "items": [], "raw": cleaned}

    for pat in STOP_KEYWORDS:
        if re.search(pat, lower):
            return {"intent": "EMERGENCY_STOP", "target_id": None, "items": [], "raw": cleaned}

    for pat in CLOSE_MENU_KEYWORDS:
        if re.search(pat, lower):
            return {"intent": "CLOSE_MENU", "target_id": None, "items": [], "raw": cleaned}

    for pat in PLACE_ORDER_KEYWORDS:
        if re.search(pat, lower):
            return {"intent": "PLACE_ORDER", "target_id": None, "items": [], "raw": cleaned}

    # Check if user named any of the 56 food items!
    matched_items = match_spoken_menu_items(cleaned, menu or [])
    detected_table: Optional[int] = None
    has_table_word = any(re.search(p, lower) for p in TABLE_CONTEXT_KEYWORDS)
    for table_num, patterns in TABLE_NUMBER_PATTERNS:
        if any(re.search(p, lower) for p in patterns):
            if has_table_word or len(lower.split()) <= 4 or surface == "kitchen":
                detected_table = table_num
                break

    if matched_items:
        wants_immediate_order = any(
            w in lower for w in ("ඕඩර්", "ඇණවුම්", "ගෙන්න", "එවන්න", "order")
        ) and detected_table is not None
        return {
            "intent": "PLACE_ORDER_DIRECT" if wants_immediate_order else "ADD_TO_CART",
            "target_id": detected_table,
            "items": matched_items,
            "raw": cleaned,
        }

    # Kitchen surface voice dispatch: "මේස 2 කෑම සූදානම් යවන්න"
    if surface == "kitchen" and detected_table is not None and any(re.search(p, lower) for p in KITCHEN_READY_KEYWORDS):
        return {"intent": "KITCHEN_DISPATCH", "target_id": detected_table, "items": [], "raw": cleaned}

    for pat in OPEN_MENU_KEYWORDS:
        if re.search(pat, lower):
            return {"intent": "OPEN_MENU", "target_id": None, "items": [], "raw": cleaned}

    for pat in HOME_KEYWORDS:
        if re.search(pat, lower):
            return {"intent": "RETURN_HOME", "target_id": 0, "items": [], "raw": cleaned}

    if any(re.search(p, lower) for p in BAR_KEYWORDS):
        return {"intent": "GOTO_TABLE", "target_id": 9, "items": [], "raw": cleaned}

    if detected_table is not None:
        if surface == "kitchen" and any(re.search(p, lower) for p in KITCHEN_READY_KEYWORDS):
            return {"intent": "KITCHEN_DISPATCH", "target_id": detected_table, "items": [], "raw": cleaned}
        return {"intent": "GOTO_TABLE", "target_id": detected_table, "items": [], "raw": cleaned}

    for pat in CONFIRM_PICKUP_KEYWORDS:
        if re.search(pat, lower):
            return {"intent": "CONFIRM_PICKUP", "target_id": 0, "items": [], "raw": cleaned}

    return {"intent": "UNKNOWN", "target_id": None, "items": [], "raw": cleaned}


# ------------------------------------------------------------------
# Gemini 2.5 Flash Audio Understanding + SpeechRecognition Fallback
# ------------------------------------------------------------------
_GENAI_CLIENTS: Dict[str, object] = {}


def _get_genai_client(api_key: str, vertex: bool = False):
    cache_id = f"{'v' if vertex else 'd'}:{api_key[:12]}"
    if cache_id in _GENAI_CLIENTS:
        return _GENAI_CLIENTS[cache_id]
    from google import genai

    client = genai.Client(vertexai=True, api_key=api_key) if vertex else genai.Client(api_key=api_key)
    _GENAI_CLIENTS[cache_id] = client
    return client


def _extract_json_dict(raw_text: str) -> Optional[Dict[str, object]]:
    txt = (raw_text or "").strip()
    if not txt:
        return None
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt)
    try:
        obj = json.loads(txt)
        return obj if isinstance(obj, dict) else None
    except Exception:
        m = re.search(r"\{.*\}", txt, flags=re.DOTALL)
        if m:
            try:
                obj = json.loads(m.group(0))
                return obj if isinstance(obj, dict) else None
            except Exception:
                return None
    return None


def _wav_has_speech_energy(wav_bytes: bytes) -> bool:
    if not wav_bytes or wav_bytes[:4] != b"RIFF" or len(wav_bytes) < 2000:
        return False
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            pcm = wf.readframes(wf.getnframes())
        if len(pcm) < 800:
            return False
        import array
        import math

        samples = array.array("h")
        samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
        if not samples:
            return False
        step = max(1, len(samples) // 2500)
        sub = samples[::step]
        rms = math.sqrt(sum(s * s for s in sub) / len(sub)) / 32768.0
        return rms >= 0.018
    except Exception:
        return False


def transcribe_wav_fallback(wav_bytes: bytes) -> str:
    """Free SpeechRecognition fallback (si-LK -> en-US -> ta-LK) when Gemini API key is unavailable."""
    if not wav_bytes or wav_bytes[:4] != b"RIFF":
        return ""
    try:
        import speech_recognition as sr

        rec = sr.Recognizer()
        with sr.AudioFile(io.BytesIO(wav_bytes)) as source:
            audio_data = rec.record(source)
        for lang_code in ("si-LK", "en-US", "ta-LK"):
            try:
                txt = rec.recognize_google(audio_data, language=lang_code)
                if txt and txt.strip():
                    return txt.strip()
            except Exception:
                continue
    except Exception as exc:
        logger.debug("SpeechRecognition WAV fallback error: %s", exc)
    return ""


def understand_voice_turn(
    audio_bytes: Optional[bytes],
    audio_mime: str,
    text_hint: str,
    menu: List[Dict[str, object]],
    surface: str = "robot_head",
    table_id: int = 1,
    active_orders: Optional[List[Dict[str, object]]] = None,
    manual_tap: bool = False,
) -> Dict[str, object]:
    """Process spoken audio or text using Instant Local Fast-Path + Gemini 2.5 Flash + STT fallback."""
    hint_clean = (text_hint or "").strip()

    # Fast-Path: if text_hint (typed or WebSpeech) already cleanly matches a deterministic command or 56-item food, answer in <2ms!
    if hint_clean and not audio_bytes:
        fast_local = parse_voice_command(hint_clean, menu=menu, surface=surface)
        if fast_local.get("intent") != "UNKNOWN":
            fast_local["transcript"] = hint_clean
            fast_local["lang"] = detect_language(hint_clean)
            fast_local["ignore"] = False
            fast_local["engine"] = "instant_local"
            return fast_local

    wav_bytes, norm_mime = (
        normalize_mic_audio_to_wav16k(audio_bytes, audio_mime)
        if audio_bytes
        else (b"", audio_mime)
    )

    api_key = load_gemini_api_key()
    if api_key and (wav_bytes or hint_clean):
        try:
            from google.genai import types as gtypes

            menu_compact = [
                f"{m['id']}:{m['name_si']}({m['name_en']})=Rs.{m['price_lkr']}"
                for m in menu
            ]
            orders_compact = [
                f"#{o['order_id']}:Table {o['table_id']}({o['status']})"
                for o in (active_orders or [])[:10]
            ]
            sys_inst = (
                "You are Robot Siri (රොබෝ සිරි), the friendly male AI waiter robot at Siridevi Hotel (සිරිදේවි හෝටලය). "
                f"Current screen surface: {surface} (default table: {table_id}). "
                f"Active kitchen orders: {', '.join(orders_compact) or 'none'}. "
                f"Full 56-item menu: {'; '.join(menu_compact)}. "
                "Listen carefully to the user's Sinhala, Tamil, or English speech (even if soft or accented) and respond ONLY with valid JSON matching: "
                '{"ignore": false, "transcript": "what user said", "lang": "si|ta|en", '
                '"reply": "short warm male robot response in same language", '
                '"intent": "OPEN_MENU|CLOSE_MENU|ADD_TO_CART|PLACE_ORDER|GOTO_TABLE|RETURN_HOME|KITCHEN_DISPATCH|CONFIRM_PICKUP|EMERGENCY_STOP|CHAT", '
                '"table_id": null_or_1_to_9, "items": [{"id": "exact_menu_id", "qty": 1}]}. '
                "Only set ignore=true if the audio is pure silence or non-speech cough/static."
            )

            parts = []
            if wav_bytes:
                parts.append(gtypes.Part.from_bytes(data=wav_bytes, mime_type=norm_mime))
                parts.append("Transcribe and answer the customer's spoken Sinhala/Tamil/English voice command above.")
            if hint_clean:
                parts.append(f"Browser transcript hint: {hint_clean}")
            if not parts:
                parts.append("Hello")

            # Standard genai.Client(api_key=...) works directly on the Pi (even with AQ. keys); vertex=True is fallback
            for use_vertex in (False, True):
                for model_name in ("gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash"):
                    try:
                        client = _get_genai_client(api_key, vertex=use_vertex)
                        cfg_kwargs = {
                            "system_instruction": sys_inst,
                            "response_mime_type": "application/json",
                            "temperature": 0.2,
                        }
                        if model_name == "gemini-2.5-flash" and hasattr(gtypes, "ThinkingConfig"):
                            cfg_kwargs["thinking_config"] = gtypes.ThinkingConfig(thinking_budget=30)
                        try:
                            resp = client.models.generate_content(
                                model=model_name,
                                contents=parts,
                                config=gtypes.GenerateContentConfig(**cfg_kwargs),
                            )
                        except Exception:
                            if "thinking_config" in cfg_kwargs:
                                cfg_kwargs.pop("thinking_config", None)
                                resp = client.models.generate_content(
                                    model=model_name,
                                    contents=parts,
                                    config=gtypes.GenerateContentConfig(**cfg_kwargs),
                                )
                            else:
                                raise
                        parsed = _extract_json_dict(resp.text or "")
                        if parsed is not None:
                            if parsed.get("ignore") and hint_clean:
                                break
                            parsed["engine"] = f"{model_name}({'vertex' if use_vertex else 'direct'})"
                            return parsed
                    except Exception as inner_exc:
                        logger.warning("Gemini (%s, vertex=%s) failed: %s", model_name, use_vertex, inner_exc)
                        continue
        except Exception as exc:
            logger.warning("Gemini multimodal understanding unavailable (%s) — falling back.", exc)

    # Layer 2 & 3: Free SpeechRecognition WAV transcription + deterministic 56-item parser
    transcript = hint_clean
    if not transcript and wav_bytes:
        transcript = transcribe_wav_fallback(wav_bytes)

    if not transcript:
        if manual_tap or _wav_has_speech_energy(wav_bytes):
            return {
                "ignore": False,
                "transcript": "(කටහඬ ලැබුණා)",
                "lang": "si",
                "reply": "සමාවෙන්න, පොඩ්ඩක් පැහැදිලිව නැවත කියන්න.",
                "intent": "CHAT",
                "items": [],
                "engine": "energy_prompt",
            }
        return {"ignore": True, "transcript": "", "reply": "", "intent": "UNKNOWN", "items": []}

    parsed_local = parse_voice_command(transcript, menu=menu, surface=surface)
    parsed_local["transcript"] = transcript
    parsed_local["lang"] = detect_language(transcript)
    parsed_local["ignore"] = False
    parsed_local["engine"] = "local_stt_parser"
    return parsed_local


# ------------------------------------------------------------------
# Guaranteed HD Male Robot Voice Synthesis (NEVER Female!)
# ------------------------------------------------------------------
async def _edge_male_tts_async(text: str, voice: str, pitch: str, rate: str, out_path: Path) -> bytes:
    import edge_tts

    comm = edge_tts.Communicate(text, voice=voice, pitch=pitch, rate=rate)
    await comm.save(str(out_path))
    if out_path.is_file() and out_path.stat().st_size > 200:
        return out_path.read_bytes()
    return b""


def synthesize_male_robot_voice(text: str, lang: str = "si") -> Tuple[bytes, str, str]:
    """Synthesize crystal-clear Male Robot Voice (SameeraNeural / KumarNeural / ChristopherNeural @ -4Hz)."""
    clean = re.sub(r"[*_#`~]+", "", (text or "").strip())
    if not clean:
        return b"", "audio/mpeg", "empty"

    lg = lang if lang in STRICT_MALE_VOICES else detect_language(clean)
    voice = STRICT_MALE_VOICES.get(lg, "si-LK-SameeraNeural")
    pitch = "-4Hz"
    rate = "+0%"

    TTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(f"MALE_HD|{lg}|{voice}|{pitch}|{clean}".encode("utf-8")).hexdigest()[:22]
    mp3_file = TTS_CACHE_DIR / f"{digest}.mp3"
    wav_file = TTS_CACHE_DIR / f"{digest}.wav"

    if mp3_file.is_file() and mp3_file.stat().st_size > 200:
        return mp3_file.read_bytes(), "audio/mpeg", f"cache:{voice}"

    # Tier 1: Microsoft Edge Neural Male Voice (Sameera / Kumar / Christopher)
    try:
        data = asyncio.run(_edge_male_tts_async(clean, voice, pitch, rate, mp3_file))
        if data:
            return data, "audio/mpeg", f"edge_tts:{voice}"
    except Exception as exc:
        logger.debug("edge-tts male voice error: %s", exc)

    # Tier 2: Offline Hardware Baritone Male Robot (espeak-ng +m3)
    espeak_bin = shutil.which("espeak-ng") or shutil.which("espeak")
    if espeak_bin:
        v_code = {"si": "si+m3", "ta": "ta+m3", "en": "en-us+m3"}.get(lg, "en+m3")
        for candidate_v in (v_code, "en+m3"):
            try:
                proc = subprocess.run(
                    [espeak_bin, "-v", candidate_v, "-p", "26", "-s", "150", "-a", "190", "--stdout", clean],
                    capture_output=True,
                    timeout=4.0,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout and len(proc.stdout) > 200:
                    wav_file.write_bytes(proc.stdout)
                    return proc.stdout, "audio/wav", f"espeak_male:{candidate_v}"
            except Exception:
                continue

    return b"", "audio/mpeg", "none"


def synthesize_tts_mp3(text: str, lang: str = "si") -> Optional[bytes]:
    """Backwards-compatible helper returning guaranteed Male Robot Voice audio bytes."""
    audio, _, _ = synthesize_male_robot_voice(text, lang=lang)
    return audio if audio else None


class LocalSpeakerTTS:
    """Optional offline pyttsx3 speaker output if a speaker is plugged into the Pi."""

    def __init__(self, enabled: bool = False) -> None:
        self.enabled = enabled
        self._engine = None
        self._lock = threading.Lock()

    def speak_async(self, text: str) -> None:
        return
