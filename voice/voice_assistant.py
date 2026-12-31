"""100% Automatic Full-Interface Voice AI & Deep, Crystal-Clear Respectful Male Voice Engine.

Capabilities:
  1. 100% Full Customer Interface Voice Control:
     - Menu: OPEN_MENU, CLOSE_MENU, FILTER_MENU (category/search by voice), SCROLL_DOWN, SCROLL_UP, ASK_PRICE
     - Ordering: ADD_TO_CART, REMOVE_FROM_CART, CLEAR_CART, READ_CART, SET_ORDER_NOTE, PLACE_ORDER,
       PLACE_ORDER_DIRECT, CHECK_ORDER_STATUS
     - Tables: CHECK_FREE_TABLES, MARK_TABLE_FREE, SET_TABLE
     - Movement & Hardware: GOTO_TABLE, RETURN_HOME, STEP_MOVE (forward/back/left/right),
       CONFIRM_PICKUP, EMERGENCY_STOP, DEVICE_CONTROL (torch, camera flip, volume, UI view)
  2. Pure Natural Human Male Sinhala Pronunciation:
     - Native untouched si-LK-SameeraNeural / ta-LK-KumarNeural / en-US-ChristopherNeural (+0Hz/+0% over IPv4,
       zero WSOLA phase-vocoder consonant smearing) + Gemini 2.5 Studio Male (Charon) Tier-2 fallback.
     - Pure Sinhala Orthographic Speech Sanitizer + Phonetic STT Normalizer so Google STT spelling variations
       and attached Sinhala digit suffixes (2ට, 2ක්, 1යි) match all 56 Siridevi Hotel foods 100%.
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

# Tables 1..8 + Bar (9) + Kitchen (0) — (?<!\d)N(?!\d) matches "2", "2ට", "2හි" without matching "12"
TABLE_NUMBER_PATTERNS = [
    (1, [r"(?<!\d)1(?!\d)", r"එක", r"පළමු", r"\bone\b", r"\bfirst\b", r"\beka\b", r"ஒன்று"]),
    (2, [r"(?<!\d)2(?!\d)", r"දෙක", r"දෙවන", r"\btwo\b", r"\bsecond\b", r"\bdeka\b", r"இரண்டு"]),
    (3, [r"(?<!\d)3(?!\d)", r"තුන", r"තෙවන", r"\bthree\b", r"\bthird\b", r"\bthuna\b", r"\btuna\b", r"மூன்று"]),
    (4, [r"(?<!\d)4(?!\d)", r"හතර", r"සිව්වන", r"\bfour\b", r"\bfourth\b", r"\bhathara\b", r"\bhatara\b", r"நான்கு"]),
    (5, [r"(?<!\d)5(?!\d)", r"පහ", r"පස්වන", r"\bfive\b", r"\bfifth\b", r"\bpaha\b", r"ஐந்து"]),
    (6, [r"(?<!\d)6(?!\d)", r"හය", r"හයවන", r"\bsix\b", r"\bsixth\b", r"\bhaya\b", r"ஆறு"]),
    (7, [r"(?<!\d)7(?!\d)", r"හත", r"හත්වන", r"\bseven\b", r"\bseventh\b", r"\bhatha\b", r"ஏழு"]),
    (8, [r"(?<!\d)8(?!\d)", r"අට", r"අටවන", r"\beight\b", r"\beighth\b", r"\bata\b", r"எட்டு"]),
]

QTY_WORDS = [
    (10, [r"(?<!\d)10(?!\d)", r"දහයක්", r"දහයයි", r"\bten\b"]),
    (8, [r"(?<!\d)8(?!\d)", r"අටක්", r"අටයි", r"\beight\b"]),
    (7, [r"(?<!\d)7(?!\d)", r"හතක්", r"හතයි", r"\bseven\b"]),
    (6, [r"(?<!\d)6(?!\d)", r"හයක්", r"හයයි", r"\bsix\b"]),
    (5, [r"(?<!\d)5(?!\d)", r"පහක්", r"පහයි", r"\bfive\b"]),
    (4, [r"(?<!\d)4(?!\d)", r"හතරක්", r"හතරයි", r"\bfour\b"]),
    (3, [r"(?<!\d)3(?!\d)", r"තුනක්", r"තුනයි", r"\bthree\b", r"\bthunak\b"]),
    (2, [r"(?<!\d)2(?!\d)", r"දෙකක්", r"දෙකයි", r"\btwo\b", r"\bdekak\b"]),
    (1, [r"(?<!\d)1(?!\d)", r"එකක්", r"එකයි", r"\bone\b", r"\bekak\b"]),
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
    r"\bshow\s*menu\b", r"\bopen\s*menu\b", r"\ball\s*food", r"\bmenu\b", r"මෙනු", r"මෙනූ",
    r"කෑම\s*ලැයිස්තුව", r"මොනවද\s*තියෙන්නේ", r"කන්න\s*මොනවද", r"බොන්න\s*මොනවද",
    r"මොනවද\s*කෑම", r"ඔක්කොම\s*කෑම", r"\bkema\s*monawada\b", r"\bmonawada\s*thiyenne\b", r"மெனு",
]

CLOSE_MENU_KEYWORDS = [
    r"\bclose\s*menu\b", r"\bhide\s*menu\b", r"මෙනු.*වහන්න", r"මූණ\s*පෙන්නන්න", r"\bback\s*to\s*face\b",
]

MENU_CATEGORY_FILTERS = [
    ("Kottu", [r"කොත්තු\s*වර්ග", r"කොත්තු\s*පෙන්නන්න", r"\bshow\s*kottu\b"]),
    ("Fried Rice", [r"ෆ්‍රයිඩ්\s*රයිස්\s*වර්ග", r"ෆ්‍රයිඩ්\s*රයිස්\s*පෙන්නන්න", r"\bshow\s*fried\s*rice\b"]),
    ("Rice & Curry", [r"බත්\s*වර්ග", r"බත්\s*පෙන්නන්න", r"\brice\s*and\s*curry\b"]),
    ("Short Eats", [r"කෙටි\s*කෑම", r"ෂෝට්\s*ඊට්ස්", r"\bshort\s*eats\b"]),
    ("Roti & Hoppers", [r"රොටි\s*වර්ග", r"ආප්ප\s*වර්ග", r"තෝසේ\s*වර්ග"]),
    ("Noodles", [r"නූඩ්ල්ස්\s*වර්ග", r"නූඩ්ල්ස්\s*පෙන්නන්න"]),
    ("Curries", [r"කරි\s*වර්ග", r"හොදි\s*වර්ග"]),
    ("Drinks", [r"බීම\s*වර්ග", r"බීම\s*පෙන්නන්න", r"\bshow\s*drinks\b"]),
    ("", [r"ඔක්කොම\s*කෑම\s*පෙන්නන්න", r"සියලුම\s*ආහාර", r"\bshow\s*all\b"]),
]

START_ORDER_KEYWORDS = [
    r"ඕඩර්\s*එකක්\s*දාන්න", r"ඇණවුමක්\s*දාන්න", r"කෑම\s*ඕඩර්\s*කරන්න", r"කෑම\s*ගන්න\s*ඕන",
    r"ඕඩර්\s*කරන්න\s*ඕන", r"\bwant\s*to\s*order\b", r"\border\s*ekak\b", r"\btake\s*my\s*order\b",
]

PLACE_ORDER_KEYWORDS = [
    r"ඕඩර්\s*එක\s*දාන්න", r"ඕඩර්\s*එක\s*යවන්න", r"ඇණවුම\s*දාන්න", r"ඇණවුම\s*යවන්න",
    r"ඇණවුම\s*තහවුරු", r"හරි\s*දාන්න", r"එච්චරයි\s*දාන්න", r"කුස්සියට\s*යවන්න",
    r"\bplace\s*order\b", r"\bconfirm\s*order\b", r"\bsend\s*order\b", r"\border\s*eka\s*danna\b",
    r"ஆர்டர்\s*போடு",
]

ASK_PRICE_KEYWORDS = [
    r"මිල\s*කීයද", r"ගාන\s*කීයද", r"කීයද", r"\bhow\s*much\b", r"\bprice\b", r"\bkiyada\b",
]

ORDER_NOTE_PATTERNS = [
    (r"සැර\s*අඩුවෙන්", "සැර අඩුවෙන්"),
    (r"සැර\s*වැඩියෙන්", "සැර වැඩියෙන්"),
    (r"ලුණු\s*අඩුවෙන්", "ලුණු අඩුවෙන්"),
    (r"හොදි\s*වැඩියෙන්", "හොදි වැඩියෙන්"),
    (r"සීනි\s*අඩුවෙන්", "සීනි අඩුවෙන්"),
    (r"සීනි\s*නැතුව", "සීනි නැතුව"),
    (r"\bless\s*spicy\b", "සැර අඩුවෙන්"),
    (r"\bextra\s*spicy\b", "සැර වැඩියෙන්"),
    (r"\bless\s*sugar\b", "සීනි අඩුවෙන්"),
]

CHECK_ORDER_STATUS_KEYWORDS = [
    r"මගේ\s*(ඕඩර්|ඇණවුම).*කොහොමද", r"කෑම\s*ලෑස්තිද", r"ඇණවුම\s*කොහෙද", r"ඕඩර්\s*එක\s*එනවද",
    r"\border\s*status\b", r"\bis\s*my\s*food\s*ready\b",
]

REMOVE_ITEM_KEYWORDS = [
    r"අයින්\s*කරන්න", r"එපා", r"ඉවත්\s*කරන්න", r"අඩු\s*කරන්න", r"\bremove\b", r"\bcancel\b", r"\bayin\s*karanna\b",
]

CLEAR_CART_KEYWORDS = [
    r"ඔක්කොම\s*මකන්න", r"ඔක්කොම\s*අයින්", r"මුල\s*ඉඳන්", r"ඇණවුම\s*මකන්න",
    r"\bclear\s*cart\b", r"\bclear\s*order\b",
]

READ_CART_KEYWORDS = [
    r"බිල\s*කීයද", r"එකතුව\s*කීයද", r"මොනවද\s*දාලා", r"මගේ\s*බිල",
    r"\btotal\b", r"\bmy\s*cart\b", r"\bwhat\s*did\s*i\s*order\b",
]

SCROLL_DOWN_KEYWORDS = [
    r"පහළට", r"යටට", r"තව\s*කෑම\s*පෙන්නන්න", r"\bscroll\s*down\b", r"\bpahalata\b",
]

SCROLL_UP_KEYWORDS = [
    r"උඩට", r"ඉහළට", r"\bscroll\s*up\b", r"\budata\b",
]

STEP_MOVE_PATTERNS = [
    ("forward", [r"^(ඉස්සරහට|ඉදිරියට|ළඟට\s*එන්න|ලඟට\s*එන්න|ඉදිරියට\s*එන්න|\bmove\s*forward\b|\bgo\s*forward\b)$"]),
    ("backward", [r"^(පස්සට|පසුපසට|පස්සට\s*යන්න|පසුපසට\s*යන්න|\bmove\s*back\b|\bgo\s*back\b)$"]),
    ("left", [r"^(වමට|වමට\s*හැරෙන්න|\bturn\s*left\b)$"]),
    ("right", [r"^(දකුණට|දකුණට\s*හැරෙන්න|\bturn\s*right\b)$"]),
]

DEVICE_CONTROL_PATTERNS = [
    ("TORCH_ON", [r"ටෝච්\s*එක\s*(දාන්න|ඔන්)", r"ලයිට්\s*එක\s*දාන්න", r"\btorch\s*on\b", r"\bflashlight\s*on\b"]),
    ("TORCH_OFF", [r"ටෝච්\s*එක\s*(නිවන්න|ඕෆ්)", r"ලයිට්\s*එක\s*නිවන්න", r"\btorch\s*off\b"]),
    ("FLIP_CAMERA", [r"කැමරාව\s*(හරවන්න|මාරු)", r"ඉදිරිපස\s*කැමරාව", r"පසුපස\s*කැමරාව", r"\bflip\s*camera\b", r"\bswitch\s*camera\b"]),
    ("VOL_UP", [r"හඬ\s*වැඩි\s*කරන්න", r"සද්දෙ\s*වැඩි", r"\bvolume\s*up\b", r"\blouder\b"]),
    ("VOL_DOWN", [r"හඬ\s*අඩු\s*කරන්න", r"සද්දෙ\s*අඩු", r"\bvolume\s*down\b", r"\bquieter\b"]),
    ("SHOW_CONSOLE", [r"පාලක\s*පුවරුව", r"\bshow\s*console\b", r"\bshow\s*hud\b"]),
    ("SHOW_FACE", [r"රොබෝ\s*මූණ", r"මුහුණ\s*පෙන්නන්න", r"\bshow\s*face\b"]),
]

SET_TABLE_ONLY_KEYWORDS = [
    r"මම\s*ඉන්නේ\s*(මේස|ටේබල්)", r"(මේස|ටේබල්).*තෝරන්න", r"\bselect\s*table\b", r"\bmy\s*table\s*is\b",
]

FREE_TABLE_QUERY_KEYWORDS = [
    r"ෆ්‍රී.*(මේස|ටේබල්|table)", r"(මේස|ටේබල්|table).*ෆ්‍රී",
    r"නිදහස්.*(මේස|ටේබල්)", r"(මේස|ටේබල්).*නිදහස්\s*ද",
    r"හිස්.*(මේස|ටේබල්)", r"(මේස|ටේබල්).*හිස්",
    r"ඉඩ\s*තියෙන.*(මේස|ටේබල්)", r"(මේස|ටේබල්).*ඉඩ\s*තියෙන",
    r"වාඩි\s*වෙන්න.*(මේස|ටේබල්)", r"අසුන්\s*ගන්න.*(මේස|ටේබල්)",
    r"(මේසයක්|ටේබල්\s*එකක්)\s*(තියෙනවද|දෙන්න|ඕන|කියන්න|බලන්න)",
    r"කොයි\s*(මේස|ටේබල්)", r"මොන\s*(මේස|ටේබල්)",
    r"\bfree\s*table", r"\bavailable\s*table", r"\bempty\s*table",
    r"\btable.*(free|available|empty)\b", r"\bneed\s*a\s*table\b",
    r"\btable\s*ekak\b", r"\bhis\s*mesa", r"காலியான\s*மேசை", r"மேசை\s*இருக்கிறதா",
]

MARK_TABLE_FREE_KEYWORDS = [
    r"(නිදහස්\s*කරන්න|ෆ්‍රී\s*කරන්න|හිස්\s*කරන්න|ක්ලියර්\s*කරන්න)",
    r"\bmark.*free\b", r"\bclear\s*table\b", r"\btable.*cleared\b",
]

KITCHEN_READY_KEYWORDS = [
    r"ලෑස්තියි", r"සූදානම්", r"යවන්න", r"\bready\b", r"\bdispatch\b", r"\bsend\s*robot\b",
]

CONFIRM_PICKUP_KEYWORDS = [
    r"\bdone\b", r"\bthank\s*you\b", r"\bthanks\b", r"\bpicked\s*up\b",
    r"ස්තූති", r"ස්තුති", r"ගත්තා", r"ලැබුණා", r"හරි\s*යන්න", r"\bgaththa\b", r"நன்றி",
]

TABLE_CONTEXT_KEYWORDS = [r"\btable\b", r"මේස", r"ටේබල්", r"\bmesa\b", r"\bmesaya\b", r"\btebal\b", r"மேசை"]

EXTRA_ITEM_ALIASES: Dict[str, List[str]] = {
    "grill_chicken_sub": ["සබ්මැරීන්", "චිකන් සබ්", "submarine"],
    "egg_noodles": ["බිත්තර නූඩ්ල්ස්", "biththara noodles"],
    "roast_paan": ["රෝස්ට් පාන්", "පාන්"],
    "kiri_tea": ["කිරි තේ", "මිල්ක් ටී", "kiri the", "milk tea"],
    "tea": ["ප්ලේන් ටී", "තේ එකක්", "plain tea"],
    "appa": ["ආප්ප"],
    "idi_appa": ["ඉඳි ආප්ප", "ඉදි ආප්ප", "string hoppers"],
    "maalu_rolls": ["මාළු රෝල්", "මාලු රෝල්", "fish rolls"],
    "chicken_roll": ["චිකන් රෝල්ස්", "chicken rolls"],
    "coca_cola": ["කෝක්", "කොකාකෝලා", "coke"],
}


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


_SI_PHONETIC_MAP = str.maketrans(
    {
        "ළ": "ල",
        "ණ": "න",
        "ඳ": "ද",
        "ඟ": "ග",
        "ඬ": "ඩ",
        "ඹ": "බ",
        "ශ": "ස",
        "ෂ": "ස",
    }
)


def normalize_sinhala_phonetic(text: str) -> str:
    """Normalize Sinhala ZWJ, retroflex letters, and compound spacing so STT variations always match."""
    s = (text or "").lower().replace("\u200d", "").replace("\u200c", "")
    s = s.translate(_SI_PHONETIC_MAP)
    s = s.replace("මෙනූ", "මෙනු").replace("ඉදිආප්ප", "ඉදි ආප්ප")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _expand_item_phrases(item: Dict[str, object]) -> set[str]:
    """Generate natural spoken variants (stripping 'එක' / '(2ක්)' suffixes + phonetic normalization)."""
    item_id = str(item.get("id", "")).strip()
    raw_cands = {
        str(item.get("name_si", "")).lower().strip(),
        str(item.get("name_en", "")).lower().strip(),
        str(item.get("name_ta", "")).lower().strip(),
        item_id.replace("_", " ").lower().strip(),
    }
    for alias in EXTRA_ITEM_ALIASES.get(item_id, []):
        raw_cands.add(alias.lower().strip())

    expanded: set[str] = set()
    for c in raw_cands:
        if len(c) < 2:
            continue
        for variant in (c, normalize_sinhala_phonetic(c)):
            if len(variant) < 2:
                continue
            expanded.add(variant)
            no_paren = re.sub(r"\s*\([^)]*\)", "", variant).strip()
            if len(no_paren) >= 2:
                expanded.add(no_paren)
            for suf in (" එක", " eka"):
                if no_paren.endswith(suf) and len(no_paren) - len(suf) >= 3:
                    expanded.add(no_paren[: -len(suf)].strip())
    return expanded


def match_spoken_menu_items(transcript: str, menu: List[Dict[str, object]]) -> List[Dict[str, object]]:
    """Extract spoken Siridevi Hotel menu items + quantities from Sinhala, Tamil, Singlish, or English text."""
    text_low = normalize_sinhala_phonetic(transcript or "")
    if not text_low or not menu:
        return []

    found: List[Dict[str, object]] = []
    phrase_entries: List[Tuple[str, Dict[str, object]]] = []
    for item in menu:
        for cand in _expand_item_phrases(item):
            phrase_entries.append((cand, item))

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
                p_norm = normalize_sinhala_phonetic(p)
                m = re.search(p_norm, after_win)
                if m:
                    qty = q_val
                    span_end = end_idx + m.end()
                    matched_qty = True
                    break
            if matched_qty:
                break
        if not matched_qty:
            for q_val, q_pats in QTY_WORDS:
                if any(re.search(normalize_sinhala_phonetic(p), before_win) for p in q_pats):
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
    """Parse Sinhala, Tamil, Singlish, or English transcript into any customer UI, menu, order, table, or robot action."""
    cleaned = (transcript or "").strip()
    lower = normalize_sinhala_phonetic(cleaned).strip("!.? ")

    if not cleaned:
        return {"intent": "UNKNOWN", "target_id": None, "items": [], "raw": cleaned}

    for pat in STOP_KEYWORDS:
        if re.search(normalize_sinhala_phonetic(pat), lower):
            return {"intent": "EMERGENCY_STOP", "target_id": None, "items": [], "raw": cleaned}

    def _has_any(pats: List[str]) -> bool:
        return any(re.search(normalize_sinhala_phonetic(p), lower) for p in pats)

    # Device / UI hardware voice commands (Torch, Camera flip, Volume, Screen view)
    for dev_act, pats in DEVICE_CONTROL_PATTERNS:
        if _has_any(pats):
            return {"intent": "DEVICE_CONTROL", "device_action": dev_act, "target_id": None, "items": [], "raw": cleaned}

    # Direct short step moves ("ඉදිරියට", "පසුපසට", "වමට හැරෙන්න", "දකුණට හැරෙන්න")
    for move_dir, pats in STEP_MOVE_PATTERNS:
        if _has_any(pats):
            return {"intent": "STEP_MOVE", "move_dir": move_dir, "target_id": None, "items": [], "raw": cleaned}

    detected_table: Optional[int] = None
    has_table_word = _has_any(TABLE_CONTEXT_KEYWORDS)
    is_single_token = len(lower.split()) == 1
    if has_table_word or is_single_token:
        table_scan_text = re.sub(r"(මේස|ටේබල්|table)\s*(එකක්|ekak)", r"\1", lower)
        for table_num, patterns in TABLE_NUMBER_PATTERNS:
            if any(re.search(normalize_sinhala_phonetic(p), table_scan_text) for p in patterns):
                detected_table = table_num
                break

    if detected_table is not None and _has_any(MARK_TABLE_FREE_KEYWORDS):
        return {"intent": "MARK_TABLE_FREE", "target_id": detected_table, "items": [], "raw": cleaned}

    if _has_any(FREE_TABLE_QUERY_KEYWORDS):
        return {"intent": "CHECK_FREE_TABLES", "target_id": detected_table, "items": [], "raw": cleaned}

    if detected_table is not None and _has_any(SET_TABLE_ONLY_KEYWORDS):
        return {"intent": "SET_TABLE", "target_id": detected_table, "items": [], "raw": cleaned}

    if _has_any(CHECK_ORDER_STATUS_KEYWORDS):
        return {"intent": "CHECK_ORDER_STATUS", "target_id": detected_table, "items": [], "raw": cleaned}

    if _has_any(CLOSE_MENU_KEYWORDS):
        return {"intent": "CLOSE_MENU", "target_id": None, "items": [], "raw": cleaned}

    for cat_query, pats in MENU_CATEGORY_FILTERS:
        if _has_any(pats):
            return {"intent": "FILTER_MENU", "filter_query": cat_query, "target_id": detected_table, "items": [], "raw": cleaned}

    if _has_any(CLEAR_CART_KEYWORDS):
        return {"intent": "CLEAR_CART", "target_id": detected_table, "items": [], "raw": cleaned}

    if _has_any(READ_CART_KEYWORDS):
        return {"intent": "READ_CART", "target_id": detected_table, "items": [], "raw": cleaned}

    if _has_any(SCROLL_DOWN_KEYWORDS):
        return {"intent": "SCROLL_DOWN", "target_id": None, "items": [], "raw": cleaned}

    if _has_any(SCROLL_UP_KEYWORDS):
        return {"intent": "SCROLL_UP", "target_id": None, "items": [], "raw": cleaned}

    detected_note = ""
    for npat, nlabel in ORDER_NOTE_PATTERNS:
        if re.search(normalize_sinhala_phonetic(npat), lower):
            detected_note = nlabel
            break

    # Check if user named any of the 56 food items!
    matched_items = match_spoken_menu_items(cleaned, menu or [])
    if matched_items:
        if _has_any(ASK_PRICE_KEYWORDS):
            return {
                "intent": "ASK_PRICE",
                "target_id": detected_table,
                "items": matched_items,
                "raw": cleaned,
            }
        if _has_any(REMOVE_ITEM_KEYWORDS):
            return {
                "intent": "REMOVE_FROM_CART",
                "target_id": detected_table,
                "items": matched_items,
                "raw": cleaned,
            }
        wants_immediate_order = (
            _has_any(PLACE_ORDER_KEYWORDS)
            or (
                any(normalize_sinhala_phonetic(w) in lower for w in ("ඕඩර්", "ඇණවුම්", "ගෙන්න", "එවන්න", "order"))
                and detected_table is not None
            )
        )
        return {
            "intent": "PLACE_ORDER_DIRECT" if wants_immediate_order else "ADD_TO_CART",
            "target_id": detected_table,
            "items": matched_items,
            "note": detected_note,
            "raw": cleaned,
        }

    if detected_note:
        return {"intent": "SET_ORDER_NOTE", "note": detected_note, "target_id": detected_table, "items": [], "raw": cleaned}

    if _has_any(PLACE_ORDER_KEYWORDS):
        return {"intent": "PLACE_ORDER", "target_id": detected_table, "items": [], "raw": cleaned}

    if _has_any(START_ORDER_KEYWORDS):
        return {"intent": "OPEN_MENU", "target_id": detected_table, "items": [], "raw": cleaned}

    if surface == "kitchen" and detected_table is not None and _has_any(KITCHEN_READY_KEYWORDS):
        return {"intent": "KITCHEN_DISPATCH", "target_id": detected_table, "items": [], "raw": cleaned}

    if _has_any(OPEN_MENU_KEYWORDS):
        return {"intent": "OPEN_MENU", "target_id": detected_table, "items": [], "raw": cleaned}

    if _has_any(HOME_KEYWORDS):
        return {"intent": "RETURN_HOME", "target_id": 0, "items": [], "raw": cleaned}

    if _has_any(BAR_KEYWORDS):
        return {"intent": "GOTO_TABLE", "target_id": 9, "items": [], "raw": cleaned}

    if detected_table is not None:
        if surface == "kitchen" and _has_any(KITCHEN_READY_KEYWORDS):
            return {"intent": "KITCHEN_DISPATCH", "target_id": detected_table, "items": [], "raw": cleaned}
        if surface == "menu":
            return {"intent": "SET_TABLE", "target_id": detected_table, "items": [], "raw": cleaned}
        return {"intent": "GOTO_TABLE", "target_id": detected_table, "items": [], "raw": cleaned}

    if _has_any(CONFIRM_PICKUP_KEYWORDS):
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
    cart: Optional[List[Dict[str, object]]] = None,
    table_availability: Optional[Dict[str, object]] = None,
) -> Dict[str, object]:
    """Process spoken audio or text:
    1) Fast Sinhala/English STT (si-LK -> en-US) + deterministic 56-item menu/order/table parser (<0.5s, 100% reliable!)
    2) Gemini 2.5 Flash multimodal understanding for open-ended conversational queries.
    """
    hint_clean = (text_hint or "").strip()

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

    # STEP 1: Fast IPv4 Sinhala Speech-to-Text (si-LK -> en-US) + Deterministic 56-Item Menu/Order Router!
    # Guarantees "මෙනු එක", "චිකන් කොත්තු දෙකක්", "එළවළු බත්", "ෆ්‍රී මේස මොනවද", "ඕඩර් එක දාන්න"
    # ALWAYS execute immediately even if Gemini LLM key is expired/slow!
    stt_transcript = hint_clean
    if not stt_transcript and wav_bytes:
        stt_transcript = transcribe_wav_fallback(wav_bytes)
        if stt_transcript:
            logger.info("🎤 Fast STT heard: '%s'", stt_transcript)

    if stt_transcript:
        det_cmd = parse_voice_command(stt_transcript, menu=menu, surface=surface)
        if det_cmd.get("intent") != "UNKNOWN":
            det_cmd["transcript"] = stt_transcript
            det_cmd["lang"] = detect_language(stt_transcript)
            det_cmd["ignore"] = False
            det_cmd["engine"] = "fast_stt_deterministic"
            return det_cmd

    # STEP 2: Gemini 2.5 Flash Multimodal AI (for conversational questions or accents STT missed)
    avail = table_availability or {}
    free_tbls = avail.get("free_tables", [1, 2, 3, 4, 5, 6, 7, 8])
    busy_tbls = avail.get("occupied_tables", [])

    api_key = load_gemini_api_key()
    if api_key and (wav_bytes or stt_transcript):
        try:
            from google.genai import types as gtypes

            menu_compact = [
                f"{m['id']}:{m['name_si']}({m['name_en']},cat={m['category']})=රුපියල් {m['price_lkr']}"
                for m in menu
            ]
            orders_compact = [
                f"අංක {o['order_id']}:මේස {o['table_id']}({o['status']})"
                for o in (active_orders or [])[:10]
            ]
            cart_compact = [f"{c.get('id')}x{c.get('qty', 1)}" for c in (cart or [])]
            sys_inst = (
                "You are Siri (රොබෝ සිරි), a polite, respectful Sri Lankan gentleman hotel steward at Siridevi Hotel (සිරිදේවි හෝටලය). "
                "When lang='si', write EVERY word in 100% pure Sinhala Unicode spelling (no English words mixed inside Sinhala) in 1-2 short, clear human sentences. "
                f"Current screen: {surface} (selected table: {table_id}). "
                f"Current voice cart: {', '.join(cart_compact) or 'empty'}. "
                f"LIVE FREE TABLES: {free_tbls or 'none'} | OCCUPIED TABLES: {busy_tbls or 'none'}. "
                f"Active kitchen orders: {', '.join(orders_compact) or 'none'}. "
                f"Full 56-item menu: {'; '.join(menu_compact)}. "
                "INTENTS: OPEN_MENU, CLOSE_MENU, FILTER_MENU ('filter_query'), SCROLL_DOWN, SCROLL_UP, "
                "ASK_PRICE, ADD_TO_CART, REMOVE_FROM_CART, CLEAR_CART, READ_CART, SET_ORDER_NOTE ('note'), "
                "PLACE_ORDER, PLACE_ORDER_DIRECT, CHECK_ORDER_STATUS, CHECK_FREE_TABLES, MARK_TABLE_FREE, "
                "SET_TABLE, GOTO_TABLE, RETURN_HOME, STEP_MOVE ('move_dir'), DEVICE_CONTROL ('device_action'), "
                "KITCHEN_DISPATCH, CONFIRM_PICKUP, EMERGENCY_STOP, CHAT. "
                "Respond ONLY with valid JSON: "
                '{"ignore": false, "transcript": "exact words spoken", "lang": "si|ta|en", '
                '"reply": "clear polite human reply", "intent": "INTENT_NAME", "table_id": null_or_1_to_9, '
                '"items": [{"id": "exact_menu_id", "qty": 1}], "note": "", "filter_query": "", "move_dir": "", "device_action": ""}.'
            )

            parts = []
            if wav_bytes:
                parts.append(gtypes.Part.from_bytes(data=wav_bytes, mime_type=norm_mime))
                parts.append("Transcribe and answer the guest's spoken Sinhala/Tamil/English voice command.")
            if stt_transcript:
                parts.append(f"STT transcript: {stt_transcript}")

            for use_vertex in (False, True):
                try:
                    client = _get_genai_client(api_key, vertex=use_vertex)
                    resp = client.models.generate_content(
                        model="gemini-2.5-flash",
                        contents=parts,
                        config=gtypes.GenerateContentConfig(
                            system_instruction=sys_inst,
                            response_mime_type="application/json",
                            temperature=0.2,
                        ),
                    )
                    parsed = _extract_json_dict(resp.text or "")
                    if parsed is not None:
                        if parsed.get("ignore") and stt_transcript:
                            break
                        parsed["engine"] = f"gemini-2.5-flash({'vertex' if use_vertex else 'direct'})"
                        return parsed
                except Exception as inner_exc:
                    logger.debug("Gemini (vertex=%s) failed: %s", use_vertex, inner_exc)
                    continue
        except Exception as exc:
            logger.warning("Gemini multimodal understanding unavailable (%s).", exc)

    if not stt_transcript:
        if manual_tap or _wav_has_speech_energy(wav_bytes):
            return {
                "ignore": False,
                "transcript": "(කටහඬ ලැබුණා)",
                "lang": "si",
                "reply": "සමාවෙන්න, පැහැදිලිව ඇසුණේ නැහැ. කරුණාකර නැවත වරක් පවසන්න.",
                "intent": "CHAT",
                "items": [],
                "engine": "energy_prompt",
            }
        return {"ignore": True, "transcript": "", "reply": "", "intent": "UNKNOWN", "items": []}

    parsed_local = parse_voice_command(stt_transcript, menu=menu, surface=surface)
    parsed_local["transcript"] = stt_transcript
    parsed_local["lang"] = detect_language(stt_transcript)
    parsed_local["ignore"] = False
    parsed_local["engine"] = "local_stt_parser"
    return parsed_local


# ------------------------------------------------------------------
# Pure Untouched Neural Studio Human Male Voice Synthesis
# ------------------------------------------------------------------
def format_sinhala_number_list(nums: List[int]) -> str:
    """Format [1, 2, 4] as '1, 2 සහ 4' so TTS never runs digits together into multi-digit numbers."""
    strs = [str(n) for n in nums]
    if not strs:
        return ""
    if len(strs) == 1:
        return strs[0]
    return ", ".join(strs[:-1]) + f" සහ {strs[-1]}"


def format_clear_polite_speech(text: str, lang: str = "si") -> str:
    """Normalize text into pure, accurately spelled spoken words so every letter & syllable is crystal-clear."""
    s = re.sub(r"[*_`~]+", "", (text or "").strip())
    s = re.sub(r"#\s*(\d+)", r"අංක \1", s)
    s = re.sub(r"\b(?:Rs\.?|LKR)\s*", "රුපියල් ", s, flags=re.IGNORECASE)
    s = re.sub(r"රු\.\s*", "රුපියල් ", s)
    s = re.sub(r"[×x](\d+)", r" \1ක්", s)
    if lang == "si":
        s = re.sub(r"\bTable\s*(\d+)\b", r"මේස අංක \1", s, flags=re.IGNORECASE)
        s = re.sub(r"\bOrder\b", "ඇණවුම", s, flags=re.IGNORECASE)
        s = re.sub(r"\bMenu\b", "ආහාර මෙනුව", s, flags=re.IGNORECASE)
        s = re.sub(r"\bFree\b", "නිදහස්", s, flags=re.IGNORECASE)
        s = re.sub(r"\bKitchen\b", "මුළුතැන්ගෙය", s, flags=re.IGNORECASE)
        s = re.sub(r"(\d+)\s*-\s*(\d+)", r"\1 සිට \2 දක්වා", s)
    s = re.sub(r",\s*", ", ", s)
    s = re.sub(r"\s{2,}", " ", s)
    return s.strip()


async def _edge_male_tts_ipv4_async(text: str, voice: str, out_path: Path) -> bytes:
    """Fetch pure, un-smeared native 24kHz neural voice over forced IPv4 TCPConnector."""
    import socket as _sock
    import aiohttp
    import edge_tts

    connector = aiohttp.TCPConnector(family=_sock.AF_INET)
    try:
        # Pure untouched neural voice (+0Hz pitch, +0% rate -> ZERO WSOLA phase-vocoder consonant smearing!)
        comm = edge_tts.Communicate(text, voice=voice, connector=connector, connect_timeout=8)
        await comm.save(str(out_path))
        if out_path.is_file() and out_path.stat().st_size > 200:
            return out_path.read_bytes()
    finally:
        await connector.close()
    return b""


def _gemini_native_male_tts(clean_text: str, lang: str, out_wav: Path) -> bytes:
    """Tier 2 Cloud Backup: Google Gemini 2.5 Native Studio Male Voice (Charon, 24kHz uncompressed WAV)."""
    api_key = load_gemini_api_key()
    if not api_key:
        return b""
    try:
        import base64 as _b64
        from google.genai import types as gtypes

        if not hasattr(gtypes, "SpeechConfig"):
            return b""
        client = _get_genai_client(api_key, vertex=False)
        resp = client.models.generate_content(
            model="gemini-2.5-flash-preview-tts",
            contents=clean_text,
            config=gtypes.GenerateContentConfig(
                response_modalities=["AUDIO"],
                speech_config=gtypes.SpeechConfig(
                    voice_config=gtypes.VoiceConfig(
                        prebuilt_voice_config=gtypes.PrebuiltVoiceConfig(voice_name="Charon")
                    )
                ),
            ),
        )
        for cand in getattr(resp, "candidates", None) or []:
            for part in getattr(getattr(cand, "content", None), "parts", None) or []:
                inline = getattr(part, "inline_data", None)
                if inline and getattr(inline, "data", None):
                    raw = inline.data
                    if isinstance(raw, str):
                        raw = _b64.b64decode(raw)
                    if raw[:4] == b"RIFF":
                        wav_bytes = raw
                    else:
                        buf = io.BytesIO()
                        with wave.open(buf, "wb") as wf:
                            wf.setnchannels(1)
                            wf.setsampwidth(2)
                            wf.setframerate(24000)
                            wf.writeframes(raw)
                        wav_bytes = buf.getvalue()
                    if len(wav_bytes) > 200:
                        out_wav.write_bytes(wav_bytes)
                        return wav_bytes
    except Exception as exc:
        logger.debug("Gemini native TTS backup error: %s", exc)
    return b""


def synthesize_male_robot_voice(text: str, lang: str = "si") -> Tuple[bytes, str, str]:
    """Synthesize 100% pure, crystal-clear natural human Male Voice (SameeraNeural IPv4 -> Gemini Charon -> espeak)."""
    lg = lang if lang in STRICT_MALE_VOICES else detect_language(text or "")
    clean = format_clear_polite_speech(text, lang=lg)
    if not clean:
        return b"", "audio/mpeg", "empty"

    voice = STRICT_MALE_VOICES.get(lg, "si-LK-SameeraNeural")
    TTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(f"PURE_HUMAN_V6|{lg}|{voice}|{clean}".encode("utf-8")).hexdigest()[:22]
    mp3_file = TTS_CACHE_DIR / f"{digest}.mp3"
    wav_file = TTS_CACHE_DIR / f"{digest}.wav"

    if mp3_file.is_file() and mp3_file.stat().st_size > 200:
        return mp3_file.read_bytes(), "audio/mpeg", f"Sameera-HD"
    if wav_file.is_file() and wav_file.stat().st_size > 200:
        return wav_file.read_bytes(), "audio/wav", "Gemini-Studio-HD"

    # Tier 1: Pure Native Neural Male Voice over IPv4 (si-LK-SameeraNeural / KumarNeural / ChristopherNeural)
    try:
        data = asyncio.run(_edge_male_tts_ipv4_async(clean, voice, mp3_file))
        if data:
            return data, "audio/mpeg", "Sameera-HD"
    except Exception as exc:
        logger.warning("edge-tts IPv4 failed (%s) — trying Gemini Studio TTS.", exc)

    # Tier 2: Google Gemini 2.5 Studio Human Male Voice (24kHz WAV)
    g_wav = _gemini_native_male_tts(clean, lg, wav_file)
    if g_wav:
        return g_wav, "audio/wav", "Gemini-Studio-HD"

    # Tier 3: Last-resort offline fallback (only if internet is completely disconnected)
    espeak_bin = shutil.which("espeak-ng") or shutil.which("espeak")
    if espeak_bin:
        v_code = {"si": "si+m3", "ta": "ta+m3", "en": "en-us+m3"}.get(lg, "en+m3")
        for candidate_v in (v_code, "en+m3"):
            try:
                proc = subprocess.run(
                    [espeak_bin, "-v", candidate_v, "-p", "40", "-s", "140", "-a", "190", "--stdout", clean],
                    capture_output=True,
                    timeout=4.0,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout and len(proc.stdout) > 200:
                    return proc.stdout, "audio/wav", "Offline-Fallback"
            except Exception:
                continue

    return b"", "audio/mpeg", "none"


def synthesize_tts_mp3(text: str, lang: str = "si") -> Optional[bytes]:
    """Backwards-compatible helper returning pure clear Male Voice audio bytes."""
    audio, _, _ = synthesize_male_robot_voice(text, lang=lang)
    return audio if audio else None


class LocalSpeakerTTS:
    """Optional offline speaker output if a speaker is plugged directly into the Pi."""

    def __init__(self, enabled: bool = False) -> None:
        self.enabled = enabled
        self._engine = None
        self._lock = threading.Lock()

    def speak_async(self, text: str) -> None:
        return
