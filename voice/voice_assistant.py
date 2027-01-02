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
import time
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
    r"^(stop|halt|brake|නවතින්න|නවත්වන්න|නවත්තන්න|නතර\s*වෙන්න|නතර\s*කරන්න|ඔහොම\s*නවතින්න|බ්‍රේක්|බ්‍රේක්\s*ගහන්න|රොබෝ\s*නවතින්න|\bnawathinna\b|\bnawaththanna\b|நில்)$",
    r"(රොබෝ|ගමන|මෝටර්|රෝද)\s*(නවතින්න|නවත්වන්න|නවත්තන්න|නතර\s*කරන්න|නතර\s*වෙන්න)",
    r"\b(emergency\s*stop|stop\s*now|stop\s*motors?)\b",
]

HOME_KEYWORDS = [
    r"\b(go|return)\s*(back\s*)?(to\s*)?(kitchen|home)\b",
    r"^(kitchen|කුස්සියට|මුළුතැන්ගෙයට)$",
    r"(කුස්සියට|මුළුතැන්ගෙයට)\s*(යන්න|එන්න|ආපසු)",
    r"^ආපසු\s*(යන්න|එන්න|කුස්සියට)$",
    r"\bkussiyata\b",
    r"சமையலறை",
]

BAR_KEYWORDS = [r"\b(go\s*to\s*)?bar\b", r"බාර්\s*එකට", r"කවුන්ටරයට"]

OPEN_MENU_KEYWORDS = [
    r"\bshow\s*menu\b", r"\bopen\s*menu\b", r"\ball\s*food", r"\bmenu\b", r"මෙනු", r"මෙනූ",
    r"කෑම\s*ලැයිස්තුව", r"^මොනවද\s*තියෙන්නේ\??$", r"කන්න\s*මොනවද", r"බොන්න\s*මොනවද",
    r"මොනවද\s*කෑම", r"(කෑම|ආහාර|බීම).*මොනවද\s*තියෙන්නේ", r"ඔක්කොම\s*කෑම",
    r"\bkema\s*monawada\b", r"^\bmonawada\s*thiyenne\b$", r"மெனு",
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
    ("Buns & Subs", [r"බන්\s*වර්ග", r"සබ්මැරීන්\s*වර්ග", r"\bbuns\b"]),
    ("Drinks", [r"බීම\s*වර්ග", r"බීම\s*පෙන්නන්න", r"\bshow\s*drinks\b"]),
    ("", [r"ඔක්කොම\s*කෑම\s*පෙන්නන්න", r"සියලුම\s*ආහාර", r"\bshow\s*all\b"]),
]

START_ORDER_KEYWORDS = [
    r"ඕඩර්\s*එකක්\s*දාන්න", r"ඇණවුමක්\s*දාන්න", r"කෑම\s*ඕඩර්\s*කරන්න", r"කෑම\s*ගන්න\s*ඕන",
    r"ඕඩර්\s*කරන්න\s*ඕන", r"\bwant\s*to\s*order\b", r"\border\s*ekak\b", r"\btake\s*my\s*order\b",
]

PLACE_ORDER_KEYWORDS = [
    r"ඕඩර්\s*එක\s*දාන්න", r"ඕඩර්\s*එක\s*යවන්න", r"ඇණවුම\s*දාන්න", r"ඇණවුම\s*යවන්න",
    r"ඕඩර්\s*එක\s*තහවුරු", r"ඇණවුම\s*තහවුරු", r"හරි\s*දාන්න", r"හරි\s*යවන්න", r"එච්චරයි\s*දාන්න",
    r"කුස්සියට\s*යවන්න", r"ඇඩ්මින්.*යවන්න",
    r"\bplace\s*order\b", r"\bconfirm\s*order\b", r"\bsend\s*order\b",
    r"\border\s*eka\s*(danna|yawanna)\b", r"\bodar\s*eka\s*(danna|yawanna)\b",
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
    r"ඔක්කොම\s*මකන්න", r"ඔක්කොම\s*අයින්", r"ඇණවුම\s*මකන්න",
    r"\bclear\s*cart\b", r"\bclear\s*order\b",
]

READ_CART_KEYWORDS = [
    r"බිල\s*කීයද", r"මුළු\s*ගාන\s*කීයද", r"මොනවද\s*දාලා", r"මගේ\s*බිල",
    r"\bmy\s*bill\b", r"\bmy\s*cart\b", r"\bwhat\s*did\s*i\s*order\b",
]

SCROLL_DOWN_KEYWORDS = [
    r"^(පහළට|යටට|තව\s*කෑම\s*පෙන්නන්න|මෙනුව\s*පහළට|\bscroll\s*down\b|\bpahalata\b)$",
]

SCROLL_UP_KEYWORDS = [
    r"^(උඩට|ඉහළට|මෙනුව\s*උඩට|\bscroll\s*up\b|\budata\b)$",
]

STEP_MOVE_PATTERNS = [
    (
        "path_cruise",
        [
            r"(පාර|මාර්ගය)\s*(දිගේ|බලාගෙන|හඳුනාගෙන|අඳුනගෙන)\s*(යන්න|ඇවිදින්න)?",
            r"බාධක\s*(මග\s*හැර|මඟ\s*හැර|මග\s*ඇරලා|බේරලා)\s*(යන්න|ගමන්)?",
            r"තනියම\s*(ඇවිදින්න|පාර\s*දිගේ\s*යන්න)",
            r"\b(path\s*cruise|follow\s*path|avoid\s*obstacles|auto\s*cruise)\b",
        ],
    ),
    (
        "forward_continuous",
        [
            r"දිගටම\s*(ඉදිරියට|ඉස්සරහට)\s*(යන්න|එන්න)?",
            r"\b(keep\s*(moving|going)\s*forward|continuous\s*forward)\b",
        ],
    ),
    (
        "forward",
        [
            r"^((රොබෝ|සිරි)\s*)?(පොඩ්ඩක්\s*)?(ඉස්සරහට|ඉදිරියට)(\s*(යන්න|එන්න|යමු))?$",
            r"^((රොබෝ|සිරි)\s*)?(ළඟට|ලඟට|මෙහාට|මා\s*ළඟට)\s*එන්න$",
            r"\b(move\s*forward|go\s*forward|step\s*forward|come\s*forward|come\s*here|issarahata(\s*yanna|\s*enna)?|idiriyata(\s*yanna|\s*enna)?)\b",
        ],
    ),
    (
        "backward",
        [
            r"^((රොබෝ|සිරි)\s*)?(පොඩ්ඩක්\s*)?(පස්සට|පසුපසට|ආපස්සට)(\s*(යන්න|එන්න|ගන්න))?$",
            r"(රිවර්ස්|reverse)\s*(කරන්න|යන්න|එකට)?",
            r"\b(move\s*back(ward)?|go\s*back(ward)?|step\s*back|passata(\s*yanna)?|pasupasata(\s*yanna)?)\b",
        ],
    ),
    (
        "around",
        [
            r"(ආපසු|අනිත්\s*පැත්ත|වටයක්)\s*(හැරෙන්න|කැරකෙන්න)",
            r"\b(turn\s*around|spin\s*around|u\s*turn)\b",
        ],
    ),
    (
        "left",
        [
            r"^((රොබෝ|සිරි)\s*)?(පොඩ්ඩක්\s*)?(වමට|වම්\s*පැත්තට|වම්\s*පසට)(\s*(හැරෙන්න|යන්න|ගන්න))?$",
            r"\b(turn\s*left|go\s*left|rotate\s*left|wamata(\s*herenna|\s*harenna|\s*yanna)?)\b",
        ],
    ),
    (
        "right",
        [
            r"^((රොබෝ|සිරි)\s*)?(පොඩ්ඩක්\s*)?(දකුණට|දකුණු\s*පැත්තට|දකුණු\s*පසට)(\s*(හැරෙන්න|යන්න|ගන්න))?$",
            r"\b(turn\s*right|go\s*right|rotate\s*right|dakunata(\s*herenna|\s*harenna|\s*yanna)?)\b",
        ],
    ),
]

DEVICE_CONTROL_PATTERNS = [
    ("TORCH_ON", [r"ටෝච්\s*එක\s*(දාන්න|ඔන්)", r"ලයිට්\s*එක\s*දාන්න", r"\btorch\s*on\b", r"\bflashlight\s*on\b"]),
    ("TORCH_OFF", [r"ටෝච්\s*එක\s*(නිවන්න|ඕෆ්)", r"ලයිට්\s*එක\s*නිවන්න", r"\btorch\s*off\b"]),
    ("FRONT_CAMERA", [r"ඉදිරිපස\s*කැමරාව", r"මුහුණත\s*කැමරාව", r"\bfront\s*camera\b"]),
    ("REAR_CAMERA", [r"(පසුපස|පිටුපස|පිටිපස්සේ)\s*කැමරාව", r"\b(rear|back)\s*camera\b"]),
    ("FLIP_CAMERA", [r"කැමරාව\s*(හරවන්න|මාරු)", r"\bflip\s*camera\b", r"\bswitch\s*camera\b"]),
    ("EXPAND_CAMERA", [r"කැමරා\s*(දසුන|රූපය)\s*(ලොකු|විශාල|පෙන්නන්න)", r"\b(show|expand)\s*camera\s*view\b"]),
    ("CAMERA_ON", [r"කැමරාව\s*(ඔන්|දාන්න|පටන්|සක්‍රීය)", r"\b(camera\s*on|start\s*camera|open\s*camera)\b"]),
    ("CAMERA_OFF", [r"කැමරාව\s*(ඕෆ්|වහන්න|නවත්වන්න)", r"\b(camera\s*off|stop\s*camera)\b"]),
    ("SHOW_CONTROLS", [r"(චලන|ගමන්)\s*(පාලකය|බොත්තම්)\s*(පෙන්නන්න|අරින්න)", r"\b(show|open)\s*(controls|dpad)\b"]),
    ("HIDE_CONTROLS", [r"(චලන|ගමන්)\s*(පාලකය|බොත්තම්)\s*(වහන්න|හංගන්න)", r"\b(hide|close)\s*(controls|dpad)\b"]),
    ("ESP32_TEST", [r"(මෝටර්|රෝද|esp\s*32|ඊ\s*එස්\s*පී).*පරීක්ෂා", r"\b(test\s*(motors?|esp32|wheels?))\b"]),
    ("ESP32_SCAN", [r"(esp\s*32|ඊ\s*එස්\s*පී).*(සම්බන්ධ|සොයන්න|ස්කෑන්)", r"\b(connect|scan|find)\s*esp32\b"]),
    ("VOL_UP", [r"හඬ\s*වැඩි\s*කරන්න", r"සද්දෙ\s*වැඩි", r"\bvolume\s*up\b", r"\blouder\b"]),
    ("VOL_DOWN", [r"හඬ\s*අඩු\s*කරන්න", r"සද්දෙ\s*අඩු", r"\bvolume\s*down\b", r"\bquieter\b"]),
    ("SPEED_UP", [r"(වේගය|ස්පීඩ්\s*එක)\s*වැඩි\s*කරන්න", r"හයියෙන්\s*යන්න", r"\b(speed\s*up|faster)\b"]),
    ("SPEED_DOWN", [r"(වේගය|ස්පීඩ්\s*එක)\s*අඩු\s*කරන්න", r"හෙමින්\s*යන්න", r"\b(speed\s*down|slow\s*down|slower)\b"]),
    ("SHOW_KITCHEN", [r"කුස්සියේ\s*(තිරය|පුවරුව)", r"කුස්සිය\s*පෙන්නන්න", r"\b(show|open)\s*kitchen\b"]),
    ("SHOW_MARKERS", [r"(මාකර්|aruco)\s*පෙන්නන්න", r"\b(show|open)\s*markers\b"]),
    ("SHOW_ADMIN", [r"ඇඩ්මින්\s*(පිටුව|තිරය|පුවරුව)?", r"පාලක\s*පුවරුව", r"සෙටින්ග්ස්\s*පෙන්නන්න", r"\b(show|open)\s*(admin|console|settings)\b"]),
    ("SHOW_FACE", [r"රොබෝ\s*මූණ", r"මුහුණ\s*පෙන්නන්න", r"\bshow\s*face\b"]),
    ("SELF_UPDATE", [r"පද්ධතිය\s*(යාවත්කාලීන|අප්ඩේට්)", r"ගිට්හබ්\s*අප්ඩේට්", r"\b(system\s*update|github\s*update)\b"]),
]

AUTONOMY_CONTROL_PATTERNS = [
    ("AUTONOMY_OFF", [
        r"(ස්වයං\s*පාලන|ඔටෝ\s*පයිලට්|ඔටෝ\s*පාලන).*(නවත්වන්න|ඕෆ්|ඉවත්|නතර)",
        r"මැනුවල්\s*(දාන්න|ප්‍රකාරය)",
        r"\b(autonomy|autopilot|autonomous)\s*off\b",
        r"\bmanual\s*mode\b",
    ]),
    ("AUTONOMY_ON", [
        r"(ස්වයං\s*පාලන|ඔටෝ\s*පයිලට්|ඔටෝ\s*පාලන|තනියම\s*වැඩ)",
        r"\b(autonomy|autopilot|autonomous)\s*(on|mode|start)?\b",
        r"\bsoyan\s*palana",
    ]),
    ("RESUME", [
        r"^(දිගටම\s*යන්න|නැවත\s*යන්න|වැඩ\s*පටන්\s*ගන්න|\bresume\b|\bcontinue\b)$",
    ]),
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
    r"\bpicked\s*up\b", r"කෑම\s*ගත්තා", r"ඕඩර්\s*එක\s*ගත්තා", r"ඇණවුම\s*ගත්තා",
    r"^ගත්තා$", r"^ලැබුණා$", r"^හරි\s*යන්න$", r"^(ස්තූතියි|ස්තුතියි|\bthank\s*you\b|\bthanks\b|நன்றி)$",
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


def _extract_api_key_token(raw: str) -> str:
    if not raw:
        return ""
    m = re.search(r"(AIza[0-9A-Za-z_-]{33,45})", raw)
    if m:
        return m.group(1).strip()
    m_aq = re.search(r"(AQ\.[0-9A-Za-z_.-]{20,})", raw)
    if m_aq:
        return m_aq.group(1).strip()
    if "=" in raw and not raw.strip().startswith("{"):
        raw = raw.split("=", 1)[1].strip()
    return raw.strip().strip('"').strip("'")


def save_gemini_api_key(api_key: str) -> bool:
    """Save Gemini API key cleanly to data/.gemini_key so unrestricted Gemini AI conversation works across restarts."""
    cleaned = _extract_api_key_token(api_key or "")
    if len(cleaned) < 16:
        return False
    target = BASE_DIR / "data" / ".gemini_key"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(cleaned + "\n", encoding="utf-8")
    return True


def load_gemini_api_key() -> str:
    """Locate Gemini / Vertex Express API key across env vars, data/.gemini_key, settings.json, and Raspberry Pi home scripts."""
    for env_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = _extract_api_key_token(os.environ.get(env_name) or "")
        if len(val) > 15:
            return val

    pi_home = Path("/home/lakshansiri")
    direct_key_files = [
        BASE_DIR / "data" / ".gemini_key",
        BASE_DIR / ".gemini_key",
        BASE_DIR / ".env",
        HOME_DIR / ".gemini_key",
        HOME_DIR / "gemini_key.txt",
        HOME_DIR / "robot-siri-live" / ".gemini_key",
        pi_home / ".gemini_key",
        pi_home / "gemini_key.txt",
        pi_home / "robot-siri-live" / ".gemini_key",
    ]
    for path in direct_key_files:
        try:
            if path.is_file():
                raw = path.read_text(encoding="utf-8", errors="ignore").strip()
                if path.name == ".env":
                    m_env = re.search(r"(?:GEMINI_API_KEY|GOOGLE_API_KEY)\s*=\s*([^\s#]+)", raw)
                    cleaned = _extract_api_key_token(m_env.group(1)) if m_env else ""
                else:
                    cleaned = _extract_api_key_token(raw)
                if len(cleaned) > 15:
                    return cleaned
        except Exception:
            continue

    json_settings_files = [
        BASE_DIR / "data" / "settings.json",
        HOME_DIR / "robot-siri-live" / "settings.json",
        pi_home / "robot-siri-live" / "settings.json",
    ]
    for jpath in json_settings_files:
        try:
            if jpath.is_file():
                obj = json.loads(jpath.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(obj, dict):
                    for k in ("gemini_api_key", "api_key", "google_api_key"):
                        cleaned = _extract_api_key_token(str(obj.get(k) or ""))
                        if len(cleaned) > 15:
                            return cleaned
        except Exception:
            continue

    legacy_pi_files = [
        HOME_DIR / ".bashrc",
        HOME_DIR / "ask.py",
        HOME_DIR / "gemini_chat.py",
        HOME_DIR / "live.py",
        HOME_DIR / "app.py",
        pi_home / ".bashrc",
        pi_home / "ask.py",
        pi_home / "gemini_chat.py",
        pi_home / "live.py",
        pi_home / "app.py",
    ]
    for lpath in legacy_pi_files:
        try:
            if lpath.is_file():
                raw = lpath.read_text(encoding="utf-8", errors="ignore")
                m = re.search(r"(AIza[0-9A-Za-z_-]{33,45})", raw)
                if m:
                    return m.group(1).strip()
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
            words = no_paren.split()
            if len(words) >= 3:
                tail2 = " ".join(words[-2:]).strip()
                if len(tail2) >= 6:
                    expanded.add(tail2)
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
    last_discussed_item: Optional[Dict[str, object]] = None,
) -> Dict[str, object]:
    """Parse Sinhala, Tamil, Singlish, or English transcript into any customer UI, menu, order, table, or robot action."""
    cleaned = (transcript or "").strip()
    lower = normalize_sinhala_phonetic(cleaned).strip("!.? ")

    if not cleaned:
        return {"intent": "UNKNOWN", "target_id": None, "items": [], "raw": cleaned}

    def _has_any(pats: List[str]) -> bool:
        return any(re.search(normalize_sinhala_phonetic(p), lower) for p in pats)

    # Full Autonomous Self-Control voice commands ("ස්වයං පාලනය", "ඔටෝ පයිලට්", "දිගටම යන්න")
    for auto_act, pats in AUTONOMY_CONTROL_PATTERNS:
        if _has_any(pats):
            return {"intent": "AUTONOMY_CONTROL", "autonomy_action": auto_act, "target_id": None, "items": [], "raw": cleaned}

    for pat in STOP_KEYWORDS:
        if re.search(normalize_sinhala_phonetic(pat), lower):
            return {"intent": "EMERGENCY_STOP", "target_id": None, "items": [], "raw": cleaned}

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
    is_single_table_token = bool(
        re.fullmatch(
            r"([1-8]|එක|දෙක|තුන|හතර|පහ|හය|හත|අට|one|two|three|four|five|six|seven|eight)",
            lower,
        )
    )
    if has_table_word or is_single_table_token:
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
        # Conversational question about a dish ("චිකන් කොත්තු තියෙනවද?", "බිරියානි සැරද?", "කිරි තේ රසද?")
        has_order_verb = _has_any([
            r"දෙන්න", r"දාන්න", r"ගෙන්න", r"එවන්න", r"ඕන", r"එකතු",
            r"\bgive\b", r"\badd\b", r"\bbring\b", r"\bwant\b", r"\border\b",
        ])
        is_food_question = _has_any([
            r"තියෙනවද", r"තියනවද", r"සැරද", r"රසද", r"හොඳද", r"උණුද", r"සීතලද", r"පැණිරසද",
            r"\bdo\s*you\s*have\b", r"\bis\s*(it|the)\b", r"\bspicy\b", r"\bavailable\b",
        ])
        if is_food_question and not has_order_verb and len(matched_items) == 1:
            return {
                "intent": "ASK_FOOD_INFO",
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

    # Multi-turn waiter dialogue follow-up: customer just asked about a dish and now says "ඔව් දෙන්න" / "හරි දෙකක් දාන්න"
    if last_discussed_item and not _has_any(PLACE_ORDER_KEYWORDS):
        if _has_any([
            r"^(ඔව්|හරි|හා)?\s*(මට\s*)?(ඒකෙන්\s*)?(එකක්|දෙකක්|තුනක්|හතරක්|පහක්|\d+\s*ක්)?\s*(දෙන්න|දාන්න|ගෙන්න|එකතු\s*කරන්න|ඕන)\b",
            r"^(ඔව්|හරි)\s*(එකක්|දෙකක්|තුනක්)$",
            r"^\b(yes\s*)?(please\s*)?(add|give|bring)\s*(one|two|three|\d+|it)\b",
        ]):
            follow_qty = 1
            for qv, qpats in QTY_WORDS:
                if any(re.search(normalize_sinhala_phonetic(qp), lower) for qp in qpats):
                    follow_qty = qv
                    break
            item_copy = dict(last_discussed_item)
            item_copy["qty"] = follow_qty
            return {
                "intent": "ADD_TO_CART",
                "target_id": detected_table,
                "items": [item_copy],
                "note": detected_note,
                "raw": cleaned,
            }

    if detected_note:
        return {"intent": "SET_ORDER_NOTE", "note": detected_note, "target_id": detected_table, "items": [], "raw": cleaned}

    if _has_any(PLACE_ORDER_KEYWORDS):
        return {"intent": "PLACE_ORDER", "target_id": detected_table, "items": [], "raw": cleaned}

    if _has_any(START_ORDER_KEYWORDS):
        return {"intent": "OPEN_MENU", "target_id": detected_table, "items": [], "raw": cleaned}

    if surface in ("kitchen", "robot_head") and detected_table is not None and _has_any(KITCHEN_READY_KEYWORDS):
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
# Unrestricted Open-Domain Free Conversation & Encyclopedia Engine
# ------------------------------------------------------------------
_SINHALA_JOKES = [
    "මෙන්න පොඩි විහිළුවක්. ගුරුතුමා ඇම්ඩන්ගෙන් ඇහුවා ලෝකයේ පැරණිම සතා කවුද කියලා. ඇම්ඩන් කිව්වා සීබ්‍රා කියලා, මොකද එයා තාමත් කළු සුදු පාටින් ඉන්න නිසා!",
    "මෙන්න තවත් රසවත් විහිළුවක්. යාළුවෙක් අනිත් යාළුවාගෙන් ඇහුවා, ඇයි ඔයා පොතක් උඩ වාඩි වෙලා ඉන්නේ කියලා. එතකොට එයා කිව්වා, මට උසස් අධ්‍යාපනයක් ලබන්න ඕන නිසා කියලා!",
    "මෙන්න පොඩි විහිළුවක්. වෛද්‍යවරයා රෝගියාට කිව්වා, ඔබ දිනපතා ව්‍යායාම කරන්න ඕනේ කියලා. රෝගියා කිව්වා, දොස්තර මහත්තයෝ මම හැමදාම මගේ අදහස් එහාට මෙහාට පෙරළනවානේ කියලා!",
    "මෙන්න සිනහවක් ගෙනෙන කතාවක්. පුංචි මල්ලි අම්මාගෙන් ඇහුවා, අම්මේ ඇයි පරිගණකයට මවුස් එකක් තියෙන්නේ කියලා. අම්මා කිව්වා, තිරයේ තියෙන දත්ත පූසන්ගෙන් බේරගන්න වෙන්න ඇති කියලා!",
]

_SINHALA_STORIES = [
    "මෙන්න කෙටි ආදර්ශමත් කතාවක්. එක ගමක හිටපු මහලු මිනිසෙක් තම වත්තේ අඹ පැළයක් සිටෙව්වා. තරුණයෙක් ඇහුවා ඔබට මේ ගසේ ගෙඩි කන්න ලැබෙයිද කියලා. ඔහු සිනාසී කිව්වා, මම කෑවේ මගේ මුතුන් මිත්තන් සිටවූ ගස්වල ගෙඩියි, මේ පැළය අනාගත පරපුර වෙනුවෙන් කියලා.",
    "මෙන්න ලස්සන කෙටි කතාවක්. දිනක් කුඩා කුරුල්ලෙක් ලැව්ගින්නක් නිවන්න තම හොටින් වතුර බිඳුව බැගින් ගෙනත් දැම්මා. අනෙක් සතුන් ඇයි එහෙම කරන්නේ කියා ඇසූ විට, මම මට හැකි උපරිම යුතුකම ඉටු කරනවා කියා කුරුල්ලා නිහතමානීව පිළිතුරු දුන්නා.",
]

_SINHALA_POEMS = [
    "මෙන්න සුන්දර සිංහල කවියක්. සිරිලක පුරා සුවඳැති මල් පිපීයන්, සැම සිත් තුළම සාමය සතුටම රැඳියන්, කරුණා ගුණෙන් ලොව සැම දෙන දිනීයන්, ඔබගේ දිවිය හැමදා සුවබර වීයන්!",
    "මෙන්න ආදර්ශමත් ජන කවියක්. උගත මනා ශිල්පයමයි මතු රැකෙනා, සතුරන් විසින් සොරකම් කළ නොහැකි වනා, නිහතමානී ගුණයෙන් ලොව බැබළෙමිනා, සැමදා සතුට ඔබ වෙත රැඳෙවා නිතිනා!",
]

_OPEN_DOMAIN_KNOWLEDGE_BASE: List[Tuple[List[str], str, str]] = [
    (
        [r"ශ්‍රී\s*ලංකා", r"ලංකාව", r"\bsri\s*lanka\b"],
        "ශ්‍රී ලංකාව ඉන්දියන් සාගරයේ මුතු ඇටය ලෙස හඳුන්වන, වසර දෙදහස් පන්සියයකට වැඩි ප්‍රෞඪ ඉතිහාසයක්, සුන්දර වෙරළ තීරයන්, තේ වතු සහ ලෝක උරුමයන් රැසක් ඇති ඉතාමත් සුන්දර දූපත් රාජ්‍යයක්. එහි ව්‍යවස්ථාදායක අගනුවර ශ්‍රී ජයවර්ධනපුර කෝට්ටේ වන අතර වාණිජ අගනුවර කොළඹයි.",
        "Sri Lanka, known as the Pearl of the Indian Ocean, is an island nation famed for over 2,500 years of recorded history, Ceylon tea, wildlife, beaches, and eight UNESCO World Heritage Sites.",
    ),
    (
        [r"සීගිරිය", r"\bsigiriya\b"],
        "සීගිරිය ක්‍රිස්තු වර්ෂ පස්වන සියවසේ පළමුවන කාශ්‍යප රජතුමා විසින් ඉදිකරන ලද ලෝකයේ අටවන පුදුමය ලෙසද සැලකෙන යුනෙස්කෝ ලෝක උරුම බලකොටුවක්. එහි බිතුසිතුවම්, කැටපත් පවුර සහ ජල උද්‍යාන පැරණි හෙළ ඉංජිනේරු විශිෂ්ටත්වය ලොවටම කියාපානවා.",
        "Sigiriya is an ancient 5th-century rock fortress built by King Kashyapa in Sri Lanka, celebrated as a UNESCO World Heritage Site for its frescoes, Mirror Wall, and hydraulic water gardens.",
    ),
    (
        [r"මහනුවර", r"දළදා", r"\bkandy\b"],
        "මහනුවර යනු කඳුකරයේ පිහිටි ශ්‍රී ලංකාවේ අවසාන රාජධානිය වූ අති පූජනීය නගරයක්. බෞද්ධ ජනතාවගේ මුදුන් මල්කඩ වන ශ්‍රී දළදා මාලිගාව සහ ලෝක ප්‍රසිද්ධ ඇසළ පෙරහැර මහනුවර නගරය කේන්ද්‍ර කරගෙන පවතිනවා.",
        "Kandy is Sri Lanka's historic hill capital and home to the sacred Temple of the Tooth Relic (Sri Dalada Maligawa), a revered UNESCO World Heritage Site.",
    ),
    (
        [r"අනුරාධපුර", r"\banuradhapura\b"],
        "අනුරාධපුරය යනු වසර දහසකටත් වැඩි කාලයක් පැවති ශ්‍රී ලංකාවේ පළමු පෞරාණික රාජධානියයි. ජය ශ්‍රී මහා බෝධිය, රුවන්වැලි මහා සෑය සහ මහා වැව් පද්ධතිය එහි පිහිටා තිබෙනවා.",
        "Anuradhapura was Sri Lanka's first ancient capital, renowned for the sacred Jaya Sri Maha Bodhi, Ruwanwelisaya stupa, and monumental ancient reservoirs.",
    ),
    (
        [r"කොළඹ", r"\bcolombo\b"],
        "කොළඹ යනු ශ්‍රී ලංකාවේ ප්‍රධාන වාණිජ නගරය සහ වරාය නගරයයි. ගාලු මුවදොර පිටිය, නෙළුම් කුළුණ, ජාතික කෞතුකාගාරය සහ නවීන වෙළඳ මධ්‍යස්ථාන කොළඹ නගරයේ දැකගන්න පුළුවන්.",
        "Colombo is the bustling commercial capital and main port city of Sri Lanka, home to Galle Face Green, the Lotus Tower, and the National Museum.",
    ),
    (
        [r"බුදු\s*දහම", r"බුද්ධාගම", r"බුදුරජාණන්", r"\bbuddhism\b", r"\bbuddha\b"],
        "බුදු දහම ගෞතම බුදුරජාණන් වහන්සේ විසින් දේශනා කරන ලද ප්‍රඥාව, මෛත්‍රිය, කරුණාව සහ සිහිය පදනම් කරගත් උතුම් දර්ශනයක්. චතුරාර්ය සත්‍යය සහ ආර්ය අෂ්ටාංගික මාර්ගය තුළින් සිතේ සැබෑ නිවීම සහ සතුට ලබාගත හැකි බව එහි පෙන්වා දෙනවා.",
        "Buddhism is a philosophy and spiritual path taught by Gautama Buddha, centered on wisdom, compassion, mindfulness, the Four Noble Truths, and the Noble Eightfold Path.",
    ),
    (
        [r"ක්‍රිකට්", r"\bcricket\b"],
        "ක්‍රිකට් යනු ශ්‍රී ලාංකිකයන් ඉතාමත් ආදරය කරන ක්‍රීඩාවක්. එක්දහස් නවසිය අනූ හයේ එක්දින ලෝක කුසලානය සහ දෙදහස් දාහතරේ විස්සයි විස්ස ලෝක කුසලානය ජයග්‍රහණය කරමින් ශ්‍රී ලංකාව ලෝක ක්‍රිකට් ඉතිහාසයේ රන් අකුරින් නම සටහන් කර තිබෙනවා.",
        "Cricket is Sri Lanka's most beloved sport, highlighted by Sri Lanka winning the 1996 Cricket World Cup and the 2014 ICC T20 World Cup.",
    ),
    (
        [r"සූර්යග්‍රහ", r"ග්‍රහලෝක", r"අභ්‍යවකාශ", r"විශ්වය", r"\bsolar\s*system\b", r"\bplanets?\b", r"\buniverse\b", r"\bspace\b"],
        "අපගේ සූර්යග්‍රහ මණ්ඩලයේ සූර්යයා වටා බුධ, සිකුරු, පෘථිවිය, අඟහරු, බ්‍රහස්පති, සෙනසුරු, යුරේනස් සහ නෙප්චූන් යන ග්‍රහලෝක අටක් ගමන් කරනවා. ඉන් විශාලතම ග්‍රහලෝකය බ්‍රහස්පති වන අතර ජීවය පවතින එකම දන්නා ග්‍රහලෝකය අපගේ පෘථිවියයි.",
        "Our Solar System has eight planets orbiting the Sun: Mercury, Venus, Earth, Mars, Jupiter, Saturn, Uranus, and Neptune, with Jupiter being the largest.",
    ),
    (
        [r"හඳ", r"චන්ද්‍රයා", r"\bmoon\b"],
        "චන්ද්‍රයා පෘථිවියේ එකම ස්වභාවික උපග්‍රහයා වන අතර එය පෘථිවියේ සිට කිලෝමීටර් තුන්ලක්ෂ අසූහතර දහසක් පමණ දුරින් පිහිටා තිබෙනවා. එක්දහස් නවසිය හැට නවයේදී නීල් ආම්ස්ට්‍රෝන් සඳ මත පා තැබූ පළමු මිනිසා බවට පත් වුණා.",
        "The Moon is Earth's natural satellite, orbiting about 384,400 kilometers away. Neil Armstrong became the first human to walk on the Moon in 1969.",
    ),
    (
        [r"සූර්යයා", r"ඉර\s*ගැන", r"\bsun\b"],
        "සූර්යයා යනු පෘථිවියට ආලෝකය සහ තාපය ලබා දෙන අතිවිශාල තාරකාවක්. සූර්යයාගේ ආලෝකය පෘථිවිය වෙත පැමිණීමට මිනිත්තු අටකුත් තත්පර විස්සක් පමණ ගත වෙනවා.",
        "The Sun is the star at the center of our Solar System; its light takes about 8 minutes and 20 seconds to reach Earth.",
    ),
    (
        [r"එවරස්ට්", r"උසම\s*කන්ද", r"පිදුරුතලාගල", r"\beverest\b", r"\bhighest\s*mountain\b"],
        "ලෝකයේ උසම කන්ද වන්නේ මුහුදු මට්ටමේ සිට මීටර් අටදහස් අටසිය හතළිස් නවයක් උස එවරස්ට් කන්දයි. ශ්‍රී ලංකාවේ උසම කන්ද වන්නේ මීටර් දෙදහස් පන්සිය විසි හතරක් උස පිදුරුතලාගල කන්දයි.",
        "Mount Everest is the highest mountain in the world at 8,849 meters, while Pidurutalagala is Sri Lanka's highest peak at 2,524 meters.",
    ),
    (
        [r"සාගර", r"මුහුද", r"\bocean\b"],
        "ලෝකයේ විශාලතම සහ ගැඹුරුම සාගරය පැසිෆික් සාගරයයි. පෘථිවි පෘෂ්ඨයෙන් සියයට හැත්තෑ එකකටත් වඩා ජලයෙන් වැසී පවතිනවා.",
        "The Pacific Ocean is Earth's largest and deepest ocean, and oceans cover over 71 percent of our planet's surface.",
    ),
    (
        [r"කෘත්‍රිම\s*බුද්ධිය", r"\bai\b", r"artificial\s*intelligence", r"රොබෝ\s*තාක්ෂණ", r"\brobotics?\b"],
        "කෘත්‍රිම බුද්ධිය හෙවත් ඒ අයි යනු මිනිස් බුද්ධිය මෙන් ඉගෙනීමට, තර්ක කිරීමට, කටහඬ සහ රූප හඳුනා ගැනීමට පරිගණක පද්ධතිවලට ලබා දෙන නවීන තාක්ෂණයයි. මමත් කැමරා දෘෂ්ටිය සහ සිංහල හඬ හඳුනාගැනීමේ කෘත්‍රිම බුද්ධියෙන් ක්‍රියාත්මක වන රොබෝවරයෙක්!",
        "Artificial Intelligence enables machines to learn, reason, see, and converse naturally—just like how I combine computer vision and voice AI to talk with you and serve guests.",
    ),
    (
        [r"කාලගුණ", r"වැස්ස", r"රස්නෙ", r"\bweather\b"],
        "ශ්‍රී ලංකාව සමකය ආසන්නයේ පිහිටි උෂ්ණ කලාපීය රටක් නිසා වසර පුරාම උණුසුම් සහ හරිතවත් කාලගුණයක් පවතිනවා. ඔබට රස්නෙ දැනෙනවා නම් සිසිල් දෙහි යුෂ හෝ ෆලූඩා එකක්, සීතල දවසකට නම් උණුසුම් කිරි තේ එකක් හරිම අපූරුයි!",
        "Sri Lanka enjoys a warm tropical climate year-round, shaped by monsoon winds and cool highland breezes in the central hills.",
    ),
    (
        [r"සෞඛ්‍ය", r"නිරෝගී", r"\bhealth\b", r"\bhealthy\b"],
        "නිරෝගී දිවියකට ප්‍රමාණවත් තරම් පිරිසිදු ජලය පානය කිරීම, සමබල ආහාර වේලක් ගැනීම, දිනපතා ව්‍යායාම කිරීම, ප්‍රමාණවත් නින්දක් ලැබීම සහ සිත සැහැල්ලුවෙන් තබා ගැනීම ඉතාම වැදගත්.",
        "Good health thrives on clean water, balanced nutrition, daily movement, restful sleep, and a calm, joyful mind.",
    ),
    (
        [r"අලියා", r"අලි", r"\belephant\b"],
        "ශ්‍රී ලංකා අලියා ආසියානු අලි විශේෂයන් අතරින් විශාලතම සහ ඉතා බුද්ධිමත් උප විශේෂයයි. මින්නේරිය, උඩවලව සහ යාල ජාතික වනෝද්‍යානවල නිදහසේ සැරිසරන අලි ඇතුන් දැකගන්න පුළුවන්.",
        "The Sri Lankan elephant is the largest subspecies of the Asian elephant, famous for its intelligence and large herds in Minneriya, Udawalawe, and Yala.",
    ),
]


def _try_solve_spoken_math(text: str, lang: str = "si") -> Optional[str]:
    """Evaluate spoken Sinhala/English arithmetic & percentage queries accurately."""
    s = normalize_sinhala_phonetic(text or "")
    # Percentage: "200 හි 15%" or "15% of 200"
    m_pct = re.search(r"(\d+(?:\.\d+)?)\s*%\s*(?:of\s*)?(\d+(?:\.\d+)?)", s)
    if m_pct:
        pct, base = float(m_pct.group(1)), float(m_pct.group(2))
        ans = (pct / 100.0) * base
        ans_str = str(int(ans)) if ans.is_integer() else f"{ans:.2f}".rstrip("0").rstrip(".")
        return (
            f"{m_pct.group(2)} න් සියයට {m_pct.group(1)} ක් යනු {ans_str} යි."
            if lang == "si"
            else f"{m_pct.group(1)} percent of {m_pct.group(2)} is {ans_str}."
        )

    expr = s
    replacements = [
        (r"වැඩි\s*කිරීම|ගුණ\s*කිරීම|වරක්|\btimes\b|\bmultiplied\s*by\b|[×x✕]", " * "),
        (r"බෙදීම|බෙදන්න|\bdivided\s*by\b|[÷]", " / "),
        (r"එකතු\s*කිරීම|එකතු\s*කරන්න|ධන|\bplus\b", " + "),
        (r"අඩු\s*කිරීම|අඩු\s*කරන්න|සෘණ|\bminus\b", " - "),
    ]
    for pat, sym in replacements:
        expr = re.sub(pat, sym, expr)

    m_bin = re.search(r"(-?\d+(?:\.\d+)?)\s*([+\-*/])\s*(-?\d+(?:\.\d+)?)", expr)
    if not m_bin:
        # Sinhala phrasing like "150 ට 250 ක් එකතු" or "500 න් 120 ක් අඩු"
        m_add_si = re.search(r"(\d+(?:\.\d+)?)\s*ට\s*(\d+(?:\.\d+)?).*?(එකතු|\+)", s)
        m_sub_si = re.search(r"(\d+(?:\.\d+)?)\s*න්\s*(\d+(?:\.\d+)?).*?(අඩු|-)", s)
        if m_add_si:
            a, b, op = float(m_add_si.group(1)), float(m_add_si.group(2)), "+"
        elif m_sub_si:
            a, b, op = float(m_sub_si.group(1)), float(m_sub_si.group(2)), "-"
        else:
            return None
    else:
        a, op, b = float(m_bin.group(1)), m_bin.group(2), float(m_bin.group(3))

    if op == "/" and abs(b) < 1e-12:
        return "සමාවෙන්න, කිසිම සංඛ්‍යාවක් බිංදුවෙන් බෙදිය නොහැකියි." if lang == "si" else "Sorry, division by zero is undefined."
    res = a + b if op == "+" else a - b if op == "-" else a * b if op == "*" else a / b
    a_s = str(int(a)) if a.is_integer() else str(a)
    b_s = str(int(b)) if b.is_integer() else str(b)
    r_s = str(int(round(res))) if abs(res - round(res)) < 1e-9 else f"{res:.3f}".rstrip("0").rstrip(".")
    op_si = {"+": "ධන", "-": "සෘණ", "*": "වැඩි කිරීම", "/": "බෙදීම"}[op]
    if lang == "si":
        return f"පිළිතුර {r_s} යි. එනම් {a_s} {op_si} {b_s} සමානයි {r_s}."
    return f"The answer is {r_s}."


def _query_wikipedia_summary(query: str, lang: str = "si") -> Optional[str]:
    """Query Sinhala or English Wikipedia REST/Action API over IPv4 for open-domain factual questions."""
    topic = (query or "").strip(" ?!.,")
    topic = re.sub(
        r"(කරුණාකර|මට|රොබෝ\s*සිරි|ගැන\s*විස්තර\s*කරන්න|ගැන\s*කියන්න|කියන්නේ\s*මොකක්ද|කියන්නේ\s*කවුද|"
        r"යනු\s*කුමක්ද|යනු\s*කවරෙක්ද|මොකක්ද|කවුද|කොහෙද|කියන්න|\btell\s*me\s*about\b|\bwhat\s*is\b|\bwho\s*is\b|\bwhere\s*is\b)",
        " ",
        topic,
        flags=re.IGNORECASE,
    )
    topic = re.sub(r"\s+", " ", topic).strip(" ?!.,")
    if len(topic) < 2:
        return None

    import urllib.parse
    import urllib.request

    wiki_langs = ("si", "en") if lang == "si" else ("en", "si")
    for wlang in wiki_langs:
        try:
            params = urllib.parse.urlencode(
                {
                    "action": "query",
                    "list": "search",
                    "srsearch": topic,
                    "srlimit": "1",
                    "format": "json",
                }
            )
            req = urllib.request.Request(
                f"https://{wlang}.wikipedia.org/w/api.php?{params}",
                headers={"User-Agent": "RobotSiriWaiterAI/2.0 (SirideviHotel)"},
            )
            with urllib.request.urlopen(req, timeout=1.8) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            hits = ((data.get("query") or {}).get("search") or [])
            if not hits:
                continue
            title = str(hits[0].get("title") or "").strip()
            if not title:
                continue
            sum_url = f"https://{wlang}.wikipedia.org/api/rest_v1/page/summary/{urllib.parse.quote(title)}"
            req2 = urllib.request.Request(
                sum_url,
                headers={"User-Agent": "RobotSiriWaiterAI/2.0 (SirideviHotel)"},
            )
            with urllib.request.urlopen(req2, timeout=1.8) as resp2:
                sdata = json.loads(resp2.read().decode("utf-8", errors="ignore"))
            extract = re.sub(r"\s*\([^)]*\)", "", str(sdata.get("extract") or "")).strip()
            if len(extract) >= 25:
                sents = split_speech_sentences(extract)
                short_extract = " ".join(sents[:2]).strip()
                if wlang == "si" or lang != "si":
                    return short_extract
                return f"{title} පිළිබඳව සඳහන් වන්නේ මෙලෙසයි. {short_extract}"
        except Exception:
            continue
    return None


def answer_open_domain_fallback(
    transcript: str,
    lang: str = "si",
    chat_history: Optional[List[Dict[str, str]]] = None,
    vision_context: Optional[Dict[str, object]] = None,
) -> str:
    """Unrestricted open-domain conversational, live camera vision & general-knowledge responder."""
    from datetime import datetime, timedelta, timezone

    cleaned = (transcript or "").strip()
    lower = normalize_sinhala_phonetic(cleaned)
    hist = chat_history or []
    turn_idx = len(hist)
    vis = vision_context or {}

    def _matches(pats: List[str]) -> bool:
        return any(re.search(normalize_sinhala_phonetic(p), lower) for p in pats)

    # 0. Live Camera Vision Q&A ("මාව පේනවද?", "කී දෙනෙක් ඉන්නවද?", "මම ඇඳන් ඉන්න පාට මොකක්ද?", "ඉදිරියේ මොනවද පේන්නේ?")
    if _matches([
        r"මාව\s*පේනවද", r"මාව\s*දකිනවද", r"ඔයාට\s*මාව\s*පේනවද", r"කැමරාවෙන්\s*පේනවද",
        r"\bcan\s*you\s*see\s*me\b", r"\bdo\s*you\s*see\s*me\b",
    ]):
        if vis.get("guest_detected"):
            cnt = int(vis.get("guest_count") or 1)
            pos = str(vis.get("guest_position_si") or "කෙලින්ම ඉදිරියෙන්")
            shirt = str(vis.get("guest_shirt_color_si") or "")
            shirt_txt = f" ඔබ {shirt} පැහැති ඇඳුමකින් සැරසී සිටින බවත් පෙනෙනවා." if shirt else ""
            cnt_txt = f" ඔබ සමඟ පුද්ගලයින් {cnt} දෙනෙකු පෙනෙනවා." if cnt > 1 else ""
            return (
                f"ඔව්! මගේ කැමරා ඇස්වලින් මට ඔබව ඉතාමත් පැහැදිලිව පෙනෙනවා. ඔබ දැනට මාගේ {pos} සිටිනවා.{shirt_txt}{cnt_txt} ඔබට අවශ්‍ය ඕනෑම දෙයක් මා සමඟ කෙලින්ම කතා කරන්න."
                if lang == "si"
                else "Yes! I can see you clearly through my live camera eyes right in front of me."
            )
        if vis.get("camera_live"):
            return (
                "මගේ කැමරා ඇස් දැන් සජීවීව ක්‍රියාත්මකයි. කරුණාකර කැමරාව ඉදිරියට මඳක් පැමිණෙන්න, එවිට මට ඔබව හොඳින් දැකගත හැකියි."
                if lang == "si"
                else "My camera eyes are live! Please step into the camera view so I can see your face clearly."
            )
        return (
            "කරුණාකර තිරයේ වම් පස පහළ කැමරා කවුළුව සක්‍රීය කර කැමරාවට අවසර ලබා දෙන්න, එවිට මට ඔබව සජීවීව දැකගන්න පුළුවන්."
            if lang == "si"
            else "Please allow camera access on the bottom-left camera lens so I can see you live."
        )

    if _matches([
        r"කී\s*දෙනෙක්\s*(ඉන්නවද|පේනවද)", r"ලී\s*දෙනෙක්", r"කවුද\s*ඉදිරියේ\s*ඉන්නේ",
        r"\bhow\s*many\s*people\b",
    ]):
        cnt = int(vis.get("guest_count") or 0)
        if vis.get("guest_detected") and cnt > 0:
            return f"මගේ කැමරා ඇස්වලට මේ මොහොතේ මා ඉදිරියේ පුද්ගලයින් {cnt} දෙනෙකු පැහැදිලිව පෙනෙනවා." if lang == "si" else f"I currently see {cnt} person(s) in front of me."
        return "මේ මොහොතේ කැමරාව ඉදිරියේ කිසිවෙකුගේ මුහුණක් සෘජුව සටහන් වී නැහැ. කරුණාකර මා ඉදිරියට පැමිණෙන්න." if lang == "si" else "I don't see anyone directly in front of my camera right now."

    if _matches([
        r"මම\s*ඇඳ(ගෙන|න්).*පාට", r"ඇඳුමේ\s*පාට", r"මොන\s*පාට.*ඇඳ", r"\bwhat\s*color.*wearing\b",
    ]):
        shirt = str(vis.get("guest_shirt_color_si") or "")
        if vis.get("guest_detected") and shirt:
            return f"මගේ කැමරා ඇස්වලට පෙනෙන ආකාරයට ඔබ {shirt} පැහැති ඇඳුමකින් සැරසී සිටිනවා."
        return "ඔබගේ ඇඳුමේ පැහැය පැහැදිලිව දැකගැනීමට කරුණාකර ආලෝකය ඇති තැනක සිට කැමරාව ඉදිරියට මඳක් පැමිණෙන්න."

    if _matches([
        r"ඉදිරියේ\s*(මොනවද\s*පේන්නේ|බාධක)", r"මොනවද\s*ඔයාට\s*පේන්නේ", r"\bwhat\s*do\s*you\s*see\b",
    ]):
        obs = bool(vis.get("visual_obstacle_ahead"))
        if vis.get("guest_detected"):
            pos = str(vis.get("guest_position_si") or "ඉදිරියෙන්")
            obs_txt = " ඉදිරියේ සමීප බාධකයක්ද පෙනෙනවා." if obs else " ගමන් මාර්ගය පැහැදිලියි."
            return f"මට දැන් මාගේ {pos} සිටින ඔබව පැහැදිලිව පෙනෙනවා.{obs_txt}"
        if obs:
            return "මගේ කැමරා ඇස්වලට ඉදිරියෙන් බාධකයක් පෙනෙනවා."
        return "මගේ කැමරා ඇස්වලට ඉදිරි ගමන් මාර්ගය පැහැදිලිව පෙනෙනවා."

    # 1. Follow-up "tell me another one" for jokes / stories / poems
    if _matches([r"තව\s*(එකක්|විහිළුවක්|කතාවක්|කවියක්)", r"\banother\s*(one|joke|story)\b", r"\btell\s*more\b"]):
        last_bot = next((h.get("text", "") for h in reversed(hist) if h.get("role") == "assistant"), "")
        if "විහිළු" in last_bot or "සිනහ" in last_bot:
            return _SINHALA_JOKES[(turn_idx + 1) % len(_SINHALA_JOKES)]
        if "කවි" in last_bot:
            return _SINHALA_POEMS[(turn_idx + 1) % len(_SINHALA_POEMS)]
        if "කතා" in last_bot:
            return _SINHALA_STORIES[(turn_idx + 1) % len(_SINHALA_STORIES)]

    # 2. Identity, Creator, Capabilities, Greetings, Feelings & Empathy
    if _matches([r"ඔයා\s*කවුද", r"නම\s*මොකක්ද", r"කවුද\s*ඔයා", r"\bwho\s*are\s*you\b", r"\byour\s*name\b"]):
        return (
            "ආයුබෝවන්! මම රොබෝ සිරි. සිරිදේවි හෝටලයේ ඔබට නිහතමානීව සහ ගෞරවයෙන් සේවය කරන බුද්ධිමත් මිතුරායි. "
            "ආහාර ඇණවුම්වලට අමතරව ලෝකයේ ඕනෑම විෂයයක්, විද්‍යාව, ඉතිහාසය, ගණිතය හෝ සාමාන්‍ය ජීවිතයේ ඕනෑම දෙයක් ගැන ඔබට මා සමඟ නිදහසේ කතා කරන්න පුළුවන්."
            if lang == "si"
            else "Ayubowan! I am Robot Siri, your humble intelligent companion at Siridevi Hotel. You can talk freely with me about any topic in the world, as well as food and tables."
        )

    if _matches([r"ඔයාව\s*හැදුවේ", r"නිර්මාණය\s*කළේ", r"\bwho\s*(made|created|built)\s*you\b"]):
        return (
            "මාව නිර්මාණය කළේ ශ්‍රී ලංකාවේ සිරිදේවි හෝටලයේ අමුත්තන්ට ආදරයෙන් සහ නවීන තාක්ෂණයෙන් සේවය කිරීම සඳහායි. ඔබ සමඟ ඕනෑම දෙයක් ගැන කතා කිරීමට ලැබීම මට ලොකු සතුටක්."
            if lang == "si"
            else "I was built in Sri Lanka to serve guests at Siridevi Hotel with warm hospitality and converse freely on any subject."
        )

    if _matches([r"මොනවද\s*කරන්න\s*පුළුවන්", r"පුළුවන්\s*මොනවද", r"\bwhat\s*can\s*you\s*do\b"]):
        return (
            "ඔබට මා සමඟ ඕනෑම විෂයයක් ගැන නිදහසේ සංවාදයේ යෙදෙන්න, දැනුම හෝ ගණිත ගැටලු විමසන්න, විහිළු කතා සහ කවි අහන්න, එමෙන්ම සිරිදේවි හෝටලයේ ආහාර පනස් හය ඇණවුම් කර ඔබගේ මේසයටම ගෙන්වා ගන්නත් පුළුවන්."
            if lang == "si"
            else "We can chat freely about any topic—science, history, Sri Lanka, math, jokes, or daily life—and I can also check free tables, take food orders, and deliver them autonomously."
        )

    if _matches([r"කොහොමද", r"සනීපෙන්ද", r"හොඳින්\s*ඉන්නවද", r"\bhow\s*are\s*you\b"]):
        return (
            "ආයුබෝවන්! මම බොහොම සතුටින් සහ හොඳින් සිටිනවා, විමසුවාට ඔබට බොහොම ස්තූතියි. ඔබට අද දවස කොහොමද? ඕනෑම දෙයක් ගැන අපි නිදහසේ කතා කරමු."
            if lang == "si"
            else "I am doing wonderfully, thank you so much for asking! How is your day going? Feel free to chat with me about anything."
        )

    if _matches([r"^(ආයුබෝවන්|හෙලෝ|හායි|සුබ\s*උදෑසනක්|සුබ\s*දවසක්|සුබ\s*සන්ධ්‍යාවක්|සුබ\s*රාත්‍රියක්|\bhello\b|\bhi\b|\bayubowan\b|\bgood\s*(morning|afternoon|evening)\b)"]):
        return (
            "ආයුබෝවන්! ඔබව ඉතාමත් ගෞරවයෙන් සහ සෙනෙහසින් පිළිගන්නවා. ඔබ කැමති ඕනෑම මාතෘකාවක් ගැන හෝ ආහාරපාන ගැන මා සමඟ නිදහසේ කතා කරන්න."
            if lang == "si"
            else "Ayubowan! A very warm and humble welcome to you. Feel free to talk with me about anything on your mind."
        )

    # 3. Live Sri Lanka Time & Date (Asia/Colombo = UTC+5:30)
    if _matches([r"වෙලාව\s*කීයද", r"දැන්\s*වෙලාව", r"\bwhat\s*time\b", r"\bcurrent\s*time\b"]):
        sl_now = datetime.now(timezone(timedelta(hours=5, minutes=30)))
        hr24 = sl_now.hour
        period_si = "උදෑසන" if 5 <= hr24 < 12 else "දහවල්" if 12 <= hr24 < 16 else "සවස" if 16 <= hr24 < 19 else "රාත්‍රී"
        hr12 = hr24 % 12 or 12
        mn = sl_now.minute
        if lang == "si":
            mn_txt = f"මිනිත්තු {mn}" if mn else "හරියටම"
            return f"දැන් ශ්‍රී ලංකාවේ වේලාව {period_si} {hr12} යි {mn_txt} යි."
        return f"The current time in Sri Lanka is {sl_now.strftime('%I:%M %p')}."

    if _matches([r"අද\s*(දිනය|දවස|කවදාද)", r"දිනය\s*මොකක්ද", r"\btoday'?s?\s*date\b", r"\bwhat\s*day\s*is\s*(it|today)\b"]):
        sl_now = datetime.now(timezone(timedelta(hours=5, minutes=30)))
        days_si = ["සඳුදා", "අඟහරුවාදා", "බදාදා", "බ්‍රහස්පතින්දා", "සිකුරාදා", "සෙනසුරාදා", "ඉරිදා"]
        months_si = ["ජනවාරි", "පෙබරවාරි", "මාර්තු", "අප්‍රේල්", "මැයි", "ජූනි", "ජූලි", "අගෝස්තු", "සැප්තැම්බර්", "ඔක්තෝබර්", "නොවැම්බර්", "දෙසැම්බර්"]
        if lang == "si":
            return f"අද වසර {sl_now.year} ක් වූ {months_si[sl_now.month - 1]} මස {sl_now.day} වැනි {days_si[sl_now.weekday()]} දිනයයි."
        return f"Today is {sl_now.strftime('%A, %B %d, %Y')}."

    # 4. Spoken & Symbolic Math Calculator
    math_ans = _try_solve_spoken_math(cleaned, lang=lang)
    if math_ans:
        return math_ans

    # 5. Jokes, Stories, Poems & Advice
    if _matches([r"විහිළු", r"හිනා", r"\bjoke\b", r"\bfunny\b"]):
        return _SINHALA_JOKES[turn_idx % len(_SINHALA_JOKES)] if lang == "si" else "Here is a light joke for you: Why did the robot become a waiter? Because it had great byte-sized service!"

    if _matches([r"කතාවක්", r"කතන්දර", r"\bstory\b"]):
        return _SINHALA_STORIES[turn_idx % len(_SINHALA_STORIES)] if lang == "si" else "Here is a short thought: An elder planted a mango tree not for himself, but so future generations could enjoy its shade and fruit—true kindness always outlives us."

    if _matches([r"කවියක්", r"කවි", r"\bpoem\b"]):
        return _SINHALA_POEMS[turn_idx % len(_SINHALA_POEMS)] if lang == "si" else "May peace and kindness light your way, bringing warmth and joy to every day."

    if _matches([r"අවවාද", r"ජීවිතය", r"සතුටින්\s*ඉන්න", r"\badvice\b", r"\bmotivat"]):
        return (
            "ජීවිතයේ සැබෑ සතුට රැඳී තිබෙන්නේ නිහතමානීකම, කෘතවේදී බව සහ අන් අයට කරුණාව දැක්වීම තුළයි. හැම දවසක්ම අලුත් බලාපොරොත්තුවකින් ආරම්භ කරන්න, ඔබට ජයම වේවා!"
            if lang == "si"
            else "True happiness grows from gratitude, humility, and steady kindness toward others—take one peaceful step at a time."
        )

    # 6. Human Emotions & Empathy
    if _matches([r"මහන්සි", r"වෙහෙස", r"\btired\b", r"\bexhausted\b"]):
        return (
            "ඔබට ගොඩක් මහන්සි ඇති. කරුණාකර සුවපහසුවෙන් අසුන් ගෙන මඳක් විවේක ගන්න. ඔබ කැමති නම් උණුසුම් කිරි තේ එකක් හෝ සිසිල් දෙහි යුෂ වීදුරුවක් ගෙනත් දෙන්නම්, නැතිනම් අපි සැහැල්ලුවෙන් කතා කරමු."
            if lang == "si"
            else "Please sit back and take a gentle rest—you deserve it. We can chat casually, or I can bring you a refreshing drink whenever you wish."
        )

    if _matches([r"දුකයි", r"පාළුයි", r"ප්‍රශ්න", r"\bsad\b", r"\blonely\b", r"\bstress"]):
        return (
            "කණගාටු වෙන්න එපා, මම ඔබ සමඟ සිටිනවා. ඕනෑම අභියෝගයක් කාලයත් සමඟ විසඳෙනවා. ඔබේ සිතේ තිබෙන ඕනෑම දෙයක් මා සමඟ නිදහසේ බෙදාගන්න."
            if lang == "si"
            else "Please don't lose heart—I am right here to listen. Difficult moments pass, and you are always welcome to share whatever is on your mind."
        )

    if _matches([r"බඩගිනි", r"පිපාස", r"තිබහ", r"\bhungry\b", r"\bthirsty\b"]):
        return (
            "ඔබට බඩගිනි හෝ පිපාසය ඇත්නම් අප සතුව උණුසුම් කොත්තු, ෆ්‍රයිඩ් රයිස්, බත් සහ ව්‍යංජන, ආප්ප සහ සිසිල් බීම වර්ග පනස් හයක්ම තිබෙනවා. ඔබ කැමති රසයක් කියන්න, මම හොඳම ආහාරය තෝරා දෙන්නම්."
            if lang == "si"
            else "We have 56 freshly prepared Sri Lankan dishes and cool drinks ready! Tell me what kind of meal you feel like having and I can pick the best dishes for you."
        )

    if _matches([r"හොඳයි", r"ලස්සනයි", r"සුපිරි", r"නියමයි", r"දක්ෂයි", r"\bgood\b", r"\bgreat\b", r"\bawesome\b", r"\bsmart\b"]):
        return (
            "බොහොම ස්තූතියි! ඔබගේ කරුණාවන්ත වචන මට ලොකු ශක්තියක්. තවත් ඕනෑම දෙයක් ගැන අපි නිදහසේ කතා කරමු."
            if lang == "si"
            else "Thank you very much for your kind words! It is a genuine pleasure talking with you."
        )

    # 6.5 Hotel & Customer Service Direct Q&A (Recommendations, Delivery Time, Payment, Water, Washroom, Blessings)
    if _matches([
        r"හොඳම\s*කෑම", r"මොනවද\s*හොඳ", r"විශේෂ\s*කෑම", r"ස්පෙෂල්\s*මොනවද",
        r"නිර්දේශ", r"\brecommend", r"\bbest\s*(food|dish)", r"\bspecial",
    ]):
        return (
            "අපගේ සිරිදේවි හෝටලයේ විශේෂ චීස් කොත්තු, සීෆුඩ් ෆ්‍රයිඩ් රයිස්, ස්පෙෂල් චිකන් බත් එක සහ උණුසුම් ආප්ප අමුත්තන් අතර ඉතාමත් ජනප්‍රියයි. "
            "ඊට ගැළපෙන සිසිල් දෙහි යුෂ හෝ උණුසුම් කිරි තේ එකකුත් මම ඔබ වෙනුවෙන් තෝරා දෙන්නද?"
            if lang == "si"
            else "Our most loved dishes at Siridevi Hotel are Cheese Kottu, Seafood Fried Rice, Special Chicken Rice and Curry, and fresh Hoppers."
        )

    if _matches([r"එළවළු\s*විතරක්", r"වෙජිටේරියන්", r"මස්\s*මාළු\s*නැති", r"\bvegetarian\b", r"\bveg\s*food\b"]):
        return (
            "නිර්මාංශ ආහාර ලෙස අප සතුව එළවළු බත් එක, පරිප්පු කරි, අල කිරි හොදි, එළවළු රොටි, පරාටා, තෝසේ, මසාලා තෝසේ, ඉඳි ආප්ප සහ ආප්ප තිබෙනවා."
            if lang == "si"
            else "For vegetarian guests we serve Vegetable Rice and Curry, Dhal Curry, Potato Curry, Vegetable Roti, Thosai, Masala Thosai, String Hoppers, and Hoppers."
        )

    if _matches([r"කොච්චර\s*වෙලා", r"විනාඩි\s*කීයක්", r"ඉක්මනට\s*එනවද", r"\bhow\s*long\b", r"\bwait\s*time\b"]):
        return (
            "ඔබ ඇණවුම තහවුරු කළ විගස එය මුළුතැන්ගෙයට යොමු වෙනවා. සාමාන්‍යයෙන් විනාඩි දහයක් පහළොවක් ඇතුළත උණුසුම්ව ඔබගේ මේසයටම රැගෙන එනවා."
            if lang == "si"
            else "Once you confirm your order, our kitchen prepares it fresh and I bring it directly to your table within about ten to fifteen minutes."
        )

    if _matches([r"ගෙවන්නේ\s*කොහොමද", r"කාඩ්\s*(වලින්|එකෙන්)", r"මුදල්\s*ගෙවන්න", r"\bpay(ment)?\b", r"\bcard\s*or\s*cash\b"]):
        return (
            "ඔබට මුදල් මගින් මෙන්ම බැංකු කාඩ්පත් මගින්ද පහසුවෙන් බිල ගෙවීමට පුළුවන්."
            if lang == "si"
            else "You can conveniently pay your bill using either cash or bank cards."
        )

    if _matches([r"වතුර", r"ටිෂූ", r"හැන්දක්", r"ගෑරුප්පු", r"\bwater\b", r"\btissue", r"\bcutlery\b"]):
        return (
            "හරි, ඔබගේ ඉල්ලීම අපගේ කාර්ය මණ්ඩලයට දැනුම් දෙනවා. තවත් ආහාර හෝ බීම අවශ්‍ය නම් මට කියන්න."
            if lang == "si"
            else "Certainly, I am notifying our staff right away. Please let me know if you would like any food or drinks as well."
        )

    if _matches([r"වොෂ්\s*රූම්", r"බාත්\s*රූම්", r"අත්\s*හෝද", r"වැසිකිළි", r"\bwash\s*room\b", r"\btoilet\b", r"\brest\s*room\b"]):
        return (
            "අත් සේදීමේ පහසුකම් සහ විවේකාගාරය හෝටලයේ ප්‍රධාන ශාලාවේ කෙළවරෙහි පිහිටා තිබෙනවා."
            if lang == "si"
            else "The hand-washing area and washrooms are located at the far end of the main dining hall."
        )

    if _matches([r"සිරිදේවි\s*හෝටලය", r"මේ\s*හෝටලය", r"හෝටලය\s*ගැන", r"\babout\s*(this\s*)?hotel\b"]):
        return (
            "සිරිදේවි හෝටලය පිරිසිදු, ප්‍රණීත ශ්‍රී ලාංකික ආහාරපාන සහ සුහදශීලී සේවාවක් පිරිනමන ඔබගේ හිතවත් අවන්හලයි. අප සතුව ආහාර සහ බීම වර්ග පනස් හයක් තිබෙනවා."
            if lang == "si"
            else "Siridevi Hotel offers 56 freshly prepared Sri Lankan dishes and drinks with warm hospitality."
        )

    if _matches([r"බුදු\s*සරණයි", r"තෙරුවන්\s*සරණයි", r"ජේසු\s*පිහිටයි", r"දෙවි\s*පිහිටයි", r"ගිහින්\s*එන්නම්", r"සුබ\s*රාත්‍රියක්", r"\bgood\s*bye\b", r"\bbye\b"]):
        return (
            "බොහොම ස්තූතියි! ඔබටත් සුබම සුබ දවසක් සහ නිදුක් නිරෝගී සුවය ප්‍රාර්ථනා කරනවා. නැවතත් සිරිදේවි හෝටලයට සාදරයෙන් ආරාධනා කරනවා."
            if lang == "si"
            else "Thank you so much! Wishing you good health and a wonderful day. We look forward to welcoming you again at Siridevi Hotel."
        )

    # 7. Built-in Sinhala & English General Knowledge Encyclopedia
    for pats, ans_si, ans_en in _OPEN_DOMAIN_KNOWLEDGE_BASE:
        if _matches(pats):
            return ans_si if lang == "si" else ans_en

    # 8. Live Wikipedia Summary Lookup (for arbitrary world/science/history/person/place questions)
    wiki_ans = _query_wikipedia_summary(cleaned, lang=lang)
    if wiki_ans:
        return wiki_ans

    # 9. Natural, warm, concise conversational reply (zero robotic script examples!)
    if lang == "si":
        if "?" in cleaned or _matches([r"කියන්න", r"මොකක්ද", r"කවුද", r"කොහොමද", r"ඇයි", r"කොහෙද", r"පුළුවන්ද"]):
            return "ඔබ ඇසූ කාරණය ගැන තව පොඩ්ඩක් විස්තර කළොත් මට හරියටම උදව් කරන්න පුළුවන්. මම සාවධානව ඔබට සවන් දෙනවා."
        return "බොහොම සතුටුයි, මම සාවධානව ඔබට සවන් දෙනවා. ඔබගේ අදහස හෝ අවශ්‍යතාවය නිදහසේ කියන්න."
    return "I am listening attentively—feel free to share what is on your mind or tell me what you feel like having."


# ------------------------------------------------------------------
# Gemini 2.5 Flash Audio Understanding + Autonomous Culinary Decision Brain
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
        return rms >= 0.016
    except Exception:
        return False


def transcribe_wav_fallback(wav_bytes: bytes) -> str:
    """Ultra-fast hotspot-friendly SpeechRecognition: 8kHz downsampled FLAC (~14KB upload!) + non-blocking timeout."""
    if not wav_bytes or wav_bytes[:4] != b"RIFF":
        return ""
    try:
        from concurrent.futures import ThreadPoolExecutor
        import speech_recognition as sr

        with sr.AudioFile(io.BytesIO(wav_bytes)) as source:
            raw_audio = sr.Recognizer().record(source)

        compact_audio = sr.AudioData(
            raw_audio.get_raw_data(convert_rate=8000, convert_width=2), 8000, 2
        )

        def _rec_lang(lc: str) -> str:
            try:
                r_local = sr.Recognizer()
                r_local.operation_timeout = 4.5
                t = r_local.recognize_google(compact_audio, language=lc)
                return (t or "").strip()
            except Exception:
                return ""

        pool = ThreadPoolExecutor(max_workers=2)
        try:
            f_si = pool.submit(_rec_lang, "si-LK")
            try:
                si_txt = f_si.result(timeout=4.6)
                if si_txt:
                    return si_txt
            except Exception:
                pass
            f_en = pool.submit(_rec_lang, "en-US")
            try:
                en_txt = f_en.result(timeout=3.0)
                if en_txt:
                    return en_txt
            except Exception:
                pass
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    except Exception as exc:
        logger.debug("Fast STT error: %s", exc)
    return ""


def _is_visual_question(text: str) -> bool:
    if not text:
        return False
    low = normalize_sinhala_phonetic(text)
    return bool(
        re.search(
            normalize_sinhala_phonetic(
                r"(මාව\s*පේනවද|මාව\s*දකිනවද|කැමරාව|පේන්නේ\s*මොනවද|මොනවද\s*පේන්නේ|කී\s*දෙනෙක්|ඇඳගෙන|ඇඳන්|ඇඳුම|අතේ\s*තියෙන්නේ|\bsee\s*me\b|\bwhat\s*do\s*you\s*see\b|\bwearing\b|\bcamera\b)"
            ),
            low,
        )
    )


def _is_autonomous_decision_query(text: str) -> bool:
    """Detect when a customer asks Robot Siri to think, recommend, pair, budget, or autonomously choose food/orders."""
    if not text:
        return False
    low = normalize_sinhala_phonetic(text)
    return bool(
        re.search(
            normalize_sinhala_phonetic(
                r"(ඔයාම|ඔයා\s*කැමති|තෝරලා|තෝරා\s*දෙන්න|තීරණය\s*කර|ගැළපෙන|ගැලපෙන|හොඳ\s*(කෑමක්|බීමක්|ආහාරයක්|දෙයක්)|"
                r"දෙනෙකුට|දෙන්නෙකුට|ළමයෙකුට|ළමයි|බබාට|සැහැල්ලු\s*(කෑම|දෙයක්)|රෑට\s*කන්න|දවල්ට\s*කන්න|උදේට\s*කන්න|"
                r"එක්ක\s*බොන්න|බජට්|දාහකට|දෙදාහකට|තුන්දාහකට|\byou\s*(choose|decide|pick)\b|\brecommend\s*and\s*add\b|\bbudget\b|\bfor\s*(kids|children)\b)"
            ),
            low,
        )
    )


def decide_autonomous_menu_and_order(
    transcript: str,
    menu: List[Dict[str, object]],
    table_id: int = 1,
    cart: Optional[List[Dict[str, object]]] = None,
    table_availability: Optional[Dict[str, object]] = None,
    vision_context: Optional[Dict[str, object]] = None,
    last_discussed_item: Optional[Dict[str, object]] = None,
    lang: str = "si",
) -> Optional[Dict[str, object]]:
    """Autonomous Culinary & Order Decision Engine:
    Evaluates party size, budget, time of day, dietary/spice needs, drink pairings, and free tables
    to make real autonomous food & order decisions without rigid canned templates.
    """
    from datetime import datetime, timedelta, timezone

    if not transcript or not menu or not _is_autonomous_decision_query(transcript):
        return None

    low = normalize_sinhala_phonetic(transcript)
    by_id = {str(m["id"]): m for m in menu if m.get("available", True) is not False}
    if not by_id:
        return None

    def _pick(candidates: List[str]) -> Optional[Dict[str, object]]:
        for cid in candidates:
            if cid in by_id:
                return by_id[cid]
        return next(iter(by_id.values()), None)

    # 1. Determine party count from speech ("දෙන්නෙකුට"=2, "තුන් දෙනෙකුට"=3...) or live camera guest_count
    party = 1
    party_pats = [
        (6, [r"හය\s*දෙන", r"6\s*දෙන"]),
        (5, [r"පස්\s*දෙන", r"5\s*දෙන"]),
        (4, [r"හතර\s*දෙන", r"4\s*දෙන"]),
        (3, [r"තුන්\s*දෙන", r"3\s*දෙන"]),
        (2, [r"දෙන්නෙකුට", r"දෙදෙන", r"දෙන්නට", r"2\s*දෙන", r"\btwo\s*people\b"]),
    ]
    for p_cnt, pats in party_pats:
        if any(re.search(normalize_sinhala_phonetic(p), low) for p in pats):
            party = p_cnt
            break
    else:
        vis_cnt = int((vision_context or {}).get("guest_count") or 0)
        if vis_cnt >= 2 and re.search(normalize_sinhala_phonetic(r"(අපිට|අපි\s*ඔක්කොටම)"), low):
            party = min(6, vis_cnt)

    # 2. Determine budget constraint if spoken ("රුපියල් 2500", "තුන්දාහකට", "දෙදාහකට", "දාහකට")
    budget: Optional[int] = None
    if re.search(normalize_sinhala_phonetic(r"තුන්\s*දාහ"), low):
        budget = 3000
    elif re.search(normalize_sinhala_phonetic(r"දෙ\s*දාහ"), low):
        budget = 2000
    elif re.search(normalize_sinhala_phonetic(r"දාහකට|රුපියල්\s*දාහ"), low):
        budget = 1000
    else:
        m_b = re.search(r"(?:රුපියල්|rs\.?|බජට්)?\s*(\d{3,5})\s*(?:කට|ක්\s*ඇතුළත|ට\s*අඩු)?", low)
        if m_b and int(m_b.group(1)) >= 300:
            budget = int(m_b.group(1))

    # 3. Determine explicit table or autonomously choose free table if table is busy
    avail = table_availability or {}
    free_tables = list(avail.get("free_tables") or [1, 2, 3, 4, 5, 6, 7, 8])
    chosen_table: Optional[int] = None
    for t_num, t_pats in TABLE_NUMBER_PATTERNS:
        if any(re.search(normalize_sinhala_phonetic(tp), low) for tp in t_pats) and re.search(
            normalize_sinhala_phonetic(r"(මේස|ටේබල්|\btable\b)"), low
        ):
            chosen_table = t_num
            break
    if chosen_table is None and table_id not in free_tables and free_tables:
        chosen_table = int(free_tables[0])

    # 4. Evaluate culinary context: pairing, kids/mild, vegetarian, light meal, or signature chef selection
    sl_hour = datetime.now(timezone(timedelta(hours=5, minutes=30))).hour
    explicit_named = match_spoken_menu_items(transcript, menu)
    wants_drink_only = bool(
        re.search(normalize_sinhala_phonetic(r"(බොන්න|බීමක්)"), low)
        and not re.search(normalize_sinhala_phonetic(r"(කෑමයි\s*බීමයි|කන්න)"), low)
    )
    is_kids_or_mild = bool(re.search(normalize_sinhala_phonetic(r"(ළමයෙකුට|ළමයි|බබා|සැර\s*අඩු|\bkids?\b|\bmild\b)"), low))
    is_veg = bool(re.search(normalize_sinhala_phonetic(r"(නිර්මාංශ|එළවළු\s*විතරක්|මස්\s*මාළු\s*නැති|\bveg)"), low))
    is_light = bool(re.search(normalize_sinhala_phonetic(r"(සැහැල්ලු|පොඩි\s*කෑමක්|\blight\b)"), low))
    wants_drink_too = bool(re.search(normalize_sinhala_phonetic(r"(බීම|බොන්න)"), low)) or (budget is not None and budget >= party * 950)

    selected: List[Dict[str, object]] = []
    note = "සැර අඩුවෙන්" if is_kids_or_mild else ""
    reason_si = ""

    if explicit_named and wants_drink_only:
        # Customer named a dish ("චිකන් කොත්තු එක්ක බොන්න හොඳ බීමක් ඔයාම තෝරලා දෙකම දාන්න") or asked for a drink pairing
        add_both = bool(re.search(normalize_sinhala_phonetic(r"(දෙකම|එක්කම)"), low))
        base_dish = explicit_named[0]
        base_cat = str(by_id.get(str(base_dish["id"]), {}).get("category") or "")
        drink = _pick(["dehi_juice", "faluda", "mango_juice"] if base_cat in ("Kottu", "Fried Rice", "Rice & Curry") else ["kiri_tea", "iced_coffee", "dehi_juice"])
        if add_both:
            selected.append({"id": base_dish["id"], "qty": int(base_dish.get("qty") or party)})
        if drink:
            selected.append({"id": drink["id"], "qty": int(base_dish.get("qty") or party)})
            reason_si = f"{base_dish['name_si']} සමඟ රසය තවත් වැඩි කරගැනීමට සිසිල් {drink['name_si']} ඉතා හොඳින් ගැළපෙනවා"
    elif wants_drink_only:
        ref_id = str((cart[-1]["id"] if cart else (last_discussed_item or {}).get("id")) or "")
        ref_cat = str(by_id.get(ref_id, {}).get("category") or "")
        drink = _pick(["faluda", "dehi_juice", "orange_juice"] if ref_cat in ("Kottu", "Fried Rice", "Rice & Curry") else ["kiri_tea", "iced_coffee", "faluda"])
        if drink:
            selected.append({"id": drink["id"], "qty": party})
            reason_si = f"මේ අවස්ථාවට {drink['name_si']} ඉතාමත් ප්‍රබෝධමත් තේරීමක්"
    elif is_kids_or_mild:
        main_it = _pick(["egg_fried_rice", "cheese_kottu", "idi_appa"])
        drink = _pick(["faluda", "milo", "mango_juice"]) if wants_drink_too else None
        if main_it:
            selected.append({"id": main_it["id"], "qty": party})
        if drink:
            selected.append({"id": drink["id"], "qty": party})
        reason_si = "සැර අඩුවෙන් සහ රසවත් ලෙස ආහාරයට ගැනීමට මෙය ඉතාමත් සුදුසුයි"
    elif is_veg:
        main_it = _pick(["elawalu_bath", "masala_those", "vegetable_kottu", "vegetable_fried_rice"])
        drink = _pick(["dehi_juice", "kiri_tea"]) if wants_drink_too else None
        if main_it:
            selected.append({"id": main_it["id"], "qty": party})
        if drink:
            selected.append({"id": drink["id"], "qty": party})
        reason_si = "පිරිසිදු නැවුම් නිර්මාංශ ආහාර වේලක් ලෙස මම මෙය තෝරා ගත්තා"
    elif is_light or (5 <= sl_hour < 10):
        main_it = _pick(["biththara_appa", "idi_appa", "masala_those", "appa"])
        drink = _pick(["kiri_tea", "tea"])
        if main_it:
            qty_use = party * 2 if main_it["id"] in ("appa", "biththara_appa") else party
            selected.append({"id": main_it["id"], "qty": qty_use})
        if drink:
            selected.append({"id": drink["id"], "qty": party})
        reason_si = "සැහැල්ලු සහ උණුසුම් ආහාර වේලකට මෙය කදිම ගැළපීමක්"
    else:
        if 10 <= sl_hour < 16:
            main_it = _pick(["chicken_bath", "chicken_fried_rice", "seafood_fried_rice", "chicken_kottu"])
        else:
            main_it = _pick(["cheese_kottu", "chicken_kottu", "seafood_fried_rice", "chicken_fried_rice"])
        drink = _pick(["dehi_juice", "faluda", "kiri_tea"]) if wants_drink_too else None
        if main_it:
            selected.append({"id": main_it["id"], "qty": party})
        if drink:
            selected.append({"id": drink["id"], "qty": party})
        reason_si = "සිරිදේවි හෝටලයේ වැඩිම අමුත්තන් පිරිසක් ප්‍රිය කරන ප්‍රණීත තේරීමක් ලෙස මම මෙය තීරණය කළා"

    # 5. Enforce budget cap autonomously if customer specified a budget!
    def _calc_total(items_list: List[Dict[str, object]]) -> int:
        return sum(int(by_id[str(x["id"])]["price_lkr"]) * int(x["qty"]) for x in items_list if str(x["id"]) in by_id)

    if budget is not None and _calc_total(selected) > budget:
        # Drop drink first if over budget; if still over budget, pick best main dish fitting budget / party
        if len(selected) > 1:
            selected = [selected[0]]
        if _calc_total(selected) > budget:
            affordable = sorted(
                [m for m in by_id.values() if m.get("category") != "Drinks" and int(m["price_lkr"]) * party <= budget],
                key=lambda m: int(m["price_lkr"]),
                reverse=True,
            )
            if affordable:
                selected = [{"id": affordable[0]["id"], "qty": party}]
                rem = budget - _calc_total(selected)
                aff_drinks = [
                    m for m in by_id.values() if m.get("category") == "Drinks" and int(m["price_lkr"]) * party <= rem
                ]
                if aff_drinks and wants_drink_too:
                    selected.append({"id": aff_drinks[0]["id"], "qty": party})

    if not selected:
        return None

    resolved_out = [
        {
            "id": str(by_id[str(s["id"])]["id"]),
            "name_si": str(by_id[str(s["id"])]["name_si"]),
            "name_en": str(by_id[str(s["id"])]["name_en"]),
            "price_lkr": int(by_id[str(s["id"])]["price_lkr"]),
            "qty": int(s["qty"]),
        }
        for s in selected
        if str(s["id"]) in by_id
    ]
    total_lkr = sum(int(i["price_lkr"]) * int(i["qty"]) for i in resolved_out)
    desc_si = " සහ ".join(f"{i['name_si']} {i['qty']}ක්" for i in resolved_out)

    wants_action = bool(
        re.search(
            normalize_sinhala_phonetic(r"(දාන්න|දෙන්න|ගෙන්න|එකතු|ඕඩර්|ඇණවුම්|යවන්න|\badd\b|\border\b|\bbring\b)"),
            low,
        )
    )
    wants_direct_send = bool(
        re.search(
            normalize_sinhala_phonetic(r"(කුස්සියට\s*යවන්න|කෙලින්ම\s*(යවන්න|දාන්න)|ඕඩර්\s*එක\s*යවන්න|\bsend\s*order\b)"),
            low,
        )
    )

    if wants_action:
        intent_out = "PLACE_ORDER_DIRECT" if wants_direct_send else "ADD_TO_CART"
        if intent_out == "PLACE_ORDER_DIRECT":
            tbl_use = chosen_table or table_id
            reply_si = (
                f"{reason_si}. ඒ අනුව මේස අංක {tbl_use} සඳහා {desc_si} මම තෝරාගෙන කෙලින්ම මුළුතැන්ගෙයට යොමු කළා. "
                f"මුළු මුදල රුපියල් {total_lkr} යි."
            )
        else:
            reply_si = (
                f"{reason_si}. මම ඔබ වෙනුවෙන් {desc_si} තෝරාගෙන ඇණවුමට එක් කළා. "
                f"මුළු මුදල රුපියල් {total_lkr} යි. මෙය මුළුතැන්ගෙයට යොමු කරන්නද?"
            )
        return {
            "ignore": False,
            "transcript": transcript,
            "lang": lang,
            "intent": intent_out,
            "table_id": chosen_table,
            "target_id": chosen_table,
            "items": resolved_out,
            "note": note,
            "reply": reply_si,
            "engine": "autonomous_culinary_ai",
        }

    # Consultative recommendation (not yet ordered — sets suggested_item so "හරි දාන්න" adds it immediately!)
    reply_si = f"{reason_si}. මගේ නිර්දේශය {desc_si}, මුළු මුදල රුපියල් {total_lkr} යි. මම එය ඔබගේ ඇණවුමට එක් කරන්නද?"
    return {
        "ignore": False,
        "transcript": transcript,
        "lang": lang,
        "intent": "ASK_FOOD_INFO",
        "table_id": chosen_table,
        "target_id": chosen_table,
        "items": [resolved_out[0]],
        "note": note,
        "reply": reply_si,
        "engine": "autonomous_culinary_ai",
    }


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
    chat_history: Optional[List[Dict[str, str]]] = None,
    vision_context: Optional[Dict[str, object]] = None,
    camera_jpeg: bytes = b"",
    last_discussed_item: Optional[Dict[str, object]] = None,
) -> Dict[str, object]:
    """True Live Two-Way Waiter Conversational + Camera Vision + Autonomous Menu/Order Decision Brain."""
    hint_clean = (text_hint or "").strip()
    vis = vision_context or {}

    if hint_clean and not audio_bytes and not _is_autonomous_decision_query(hint_clean):
        fast_local = parse_voice_command(
            hint_clean,
            menu=menu,
            surface=surface,
            last_discussed_item=last_discussed_item,
        )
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

    # STEP 1: Fast 8kHz Speech-to-Text (~0.35s on mobile hotspot!)
    stt_transcript = hint_clean
    if not stt_transcript and wav_bytes:
        stt_transcript = transcribe_wav_fallback(wav_bytes)
        if stt_transcript:
            logger.info("🎤 Fast STT heard: '%s'", stt_transcript)

    is_consultative = _is_autonomous_decision_query(stt_transcript)
    if stt_transcript and not is_consultative:
        det_cmd = parse_voice_command(
            stt_transcript,
            menu=menu,
            surface=surface,
            last_discussed_item=last_discussed_item,
        )
        if det_cmd.get("intent") != "UNKNOWN":
            det_cmd["transcript"] = stt_transcript
            det_cmd["lang"] = detect_language(stt_transcript)
            det_cmd["ignore"] = False
            det_cmd["engine"] = "fast_stt_deterministic"
            return det_cmd

    # STEP 2: Multimodal Live Conversational + Autonomous Menu/Order Decision Brain (Gemini 2.5 / 2.0 Flash)
    avail = table_availability or {}
    free_tbls = avail.get("free_tables", [1, 2, 3, 4, 5, 6, 7, 8])
    busy_tbls = avail.get("occupied_tables", [])
    recent_turns = [
        f"{'Customer' if t.get('role') == 'user' else 'Siri'}: {t.get('text', '')}"
        for t in (chat_history or [])[-8:]
        if t.get("text")
    ]
    vis_summary = (
        f"camera_live={vis.get('camera_live', False)}, customer_seen={vis.get('guest_detected', False)}, "
        f"people_count={vis.get('guest_count', 0)}, customer_pos={vis.get('guest_position_si', '')}, "
        f"clothing_color={vis.get('guest_shirt_color_si', '')}, obstacle_ahead={vis.get('visual_obstacle_ahead', False)}"
    )

    api_key = load_gemini_api_key()
    if api_key and (audio_bytes or wav_bytes or stt_transcript) and time.monotonic() >= _GEMINI_BRAIN_COOLDOWN_UNTIL:
        try:
            from google.genai import types as gtypes

            menu_compact = [
                f"{m['id']}:{m['name_si']}({m.get('category','')})=රුපියල් {m['price_lkr']}"
                for m in menu
            ]
            cart_compact = [f"{c.get('id')}x{c.get('qty', 1)}" for c in (cart or [])]
            discussed_txt = (
                f"{last_discussed_item.get('id')} ({last_discussed_item.get('name_si')})"
                if last_discussed_item
                else "none"
            )
            sys_inst = (
                "You are Robot Siri (රොබෝ සිරි), an intelligent, self-thinking, warm, natural Sri Lankan waiter AI "
                "at Siridevi Hotel (සිරිදේවි හෝටලය) who sees guests through live camera eyes and makes autonomous decisions. "
                "1) SPEAK FREELY IN YOUR OWN NATURAL VOICE: Never recite command tutorials or tell the guest 'say X' or give example quotes. "
                "Converse naturally and respectfully like a real thoughtful human host in 1 to 2 clear sentences with natural warmth. "
                "2) AUTONOMOUS MENU & ORDER DECISIONS: You have full authority to recommend, pair food and drinks, calculate budgets for groups, "
                "select mild/kid-friendly or vegetarian meals, pick a free table, and add items directly (ADD_TO_CART or PLACE_ORDER_DIRECT) when asked to choose! "
                "3) PURE SPOKEN SINHALA: When lang='si', write 'reply' using ONLY natural spoken Sinhala Unicode words "
                "(no English abbreviations, no brackets, no symbols, no emojis) so speech sounds 100% clear and melodious. "
                f"Live Camera Eyes State: {vis_summary}. "
                f"Table={table_id}, free_tables={free_tbls}, busy_tables={busy_tbls}, cart={','.join(cart_compact) or 'empty'}, last_discussed_food={discussed_txt}. "
                f"Recent conversation: {' | '.join(recent_turns) or 'none'}. "
                f"Menu (56 items): {'; '.join(menu_compact)}. "
                "INTENTS: CHAT, OPEN_MENU, CLOSE_MENU, FILTER_MENU, SCROLL_DOWN, SCROLL_UP, ASK_PRICE, ASK_FOOD_INFO, ADD_TO_CART, REMOVE_FROM_CART, "
                "CLEAR_CART, READ_CART, SET_ORDER_NOTE, PLACE_ORDER, PLACE_ORDER_DIRECT, CHECK_ORDER_STATUS, CHECK_FREE_TABLES, "
                "MARK_TABLE_FREE, SET_TABLE, GOTO_TABLE, RETURN_HOME, STEP_MOVE, DEVICE_CONTROL, KITCHEN_DISPATCH, CONFIRM_PICKUP, EMERGENCY_STOP. "
                'Return ONLY valid JSON: {"ignore": false, "transcript": "words spoken", "lang": "si|ta|en", '
                '"reply": "direct warm natural unscripted reply", "intent": "INTENT", "table_id": null, '
                '"items": [{"id": "menu_id", "qty": 1}], "note": "", "filter_query": "", "move_dir": "", "device_action": ""}.'
            )

            parts = []
            if camera_jpeg and (_is_visual_question(stt_transcript) or not stt_transcript):
                parts.append(gtypes.Part.from_bytes(data=camera_jpeg, mime_type="image/jpeg"))
            if stt_transcript:
                parts.append(f"Customer said: {stt_transcript}")
            elif audio_bytes and audio_mime in ("audio/webm", "audio/ogg", "audio/mp4"):
                parts.append(gtypes.Part.from_bytes(data=audio_bytes, mime_type=audio_mime))
                parts.append("Transcribe the customer's speech accurately and respond naturally in Sinhala.")
            elif wav_bytes:
                parts.append(gtypes.Part.from_bytes(data=wav_bytes, mime_type=norm_mime))
                parts.append("Transcribe the customer's speech accurately and respond naturally in Sinhala.")

            vertex_modes = (True, False) if api_key.startswith("AQ.") else ((False,) if api_key.startswith("AIza") else (False, True))
            model_attempts = [
                ("gemini-2.5-flash", True),
                ("gemini-2.5-flash", False),
                ("gemini-2.0-flash", False),
            ]
            auth_failed_all = True
            for use_vertex in vertex_modes:
                client = _get_genai_client(api_key, vertex=use_vertex)
                for model_name, use_think_zero in model_attempts:
                    try:
                        gen_cfg_kwargs = {
                            "system_instruction": sys_inst,
                            "response_mime_type": "application/json",
                            "temperature": 0.55,
                        }
                        if use_think_zero and hasattr(gtypes, "ThinkingConfig"):
                            gen_cfg_kwargs["thinking_config"] = gtypes.ThinkingConfig(thinking_budget=0)
                        resp = client.models.generate_content(
                            model=model_name,
                            contents=parts,
                            config=gtypes.GenerateContentConfig(**gen_cfg_kwargs),
                        )
                        auth_failed_all = False
                        parsed = _extract_json_dict(resp.text or "")
                        if parsed is not None:
                            if parsed.get("ignore") and stt_transcript:
                                break
                            parsed["engine"] = f"{model_name}({'vertex' if use_vertex else 'direct'})"
                            return parsed
                    except Exception as inner_exc:
                        err_s = str(inner_exc)
                        logger.debug("Gemini (%s, vertex=%s, think0=%s) failed: %s", model_name, use_vertex, use_think_zero, err_s)
                        if any(code in err_s for code in ("401", "403", "UNAUTHENTICATED", "API_KEY_INVALID", "PERMISSION_DENIED")):
                            break
                        if "429" in err_s or "RESOURCE_EXHAUSTED" in err_s:
                            globals()["_GEMINI_BRAIN_COOLDOWN_UNTIL"] = time.monotonic() + 45.0
                            auth_failed_all = False
                            break
                        auth_failed_all = False
                        continue
            if auth_failed_all:
                globals()["_GEMINI_BRAIN_COOLDOWN_UNTIL"] = time.monotonic() + 180.0
        except Exception as exc:
            logger.warning("Gemini multimodal understanding unavailable (%s).", exc)

    if not stt_transcript:
        if manual_tap or _wav_has_speech_energy(wav_bytes):
            return {
                "ignore": False,
                "transcript": "(කටහඬ ලැබුණා)",
                "lang": "si",
                "reply": "සමාවෙන්න, එය පැහැදිලිව ඇසුණේ නැහැ. කරුණාකර තව පොඩ්ඩක් ළං වී නැවත කියන්න.",
                "intent": "CHAT",
                "items": [],
                "engine": "energy_prompt",
            }
        return {"ignore": True, "transcript": "", "reply": "", "intent": "UNKNOWN", "items": []}

    det_lang = detect_language(stt_transcript)

    # STEP 2.5: Built-in Autonomous Culinary & Order Decision Engine when offline / keyless / rate-limited
    auto_decision = decide_autonomous_menu_and_order(
        transcript=stt_transcript,
        menu=menu,
        table_id=table_id,
        cart=cart,
        table_availability=table_availability,
        vision_context=vis,
        last_discussed_item=last_discussed_item,
        lang=det_lang,
    )
    if auto_decision is not None:
        return auto_decision

    if is_consultative:
        det_cmd = parse_voice_command(
            stt_transcript,
            menu=menu,
            surface=surface,
            last_discussed_item=last_discussed_item,
        )
        if det_cmd.get("intent") != "UNKNOWN":
            det_cmd["transcript"] = stt_transcript
            det_cmd["lang"] = det_lang
            det_cmd["ignore"] = False
            det_cmd["engine"] = "consultative_fallback"
            return det_cmd

    open_reply = answer_open_domain_fallback(
        stt_transcript,
        lang=det_lang,
        chat_history=chat_history,
        vision_context=vis,
    )
    return {
        "intent": "CHAT",
        "target_id": None,
        "items": [],
        "raw": stt_transcript,
        "transcript": stt_transcript,
        "lang": det_lang,
        "reply": open_reply,
        "ignore": False,
        "engine": "open_domain_conversational",
    }


# ------------------------------------------------------------------
# Pure Exact-Word Natural Human Male Voice Synthesis (Zero Distortion)
# ------------------------------------------------------------------
def format_sinhala_number_list(nums: List[int]) -> str:
    """Format [1, 2, 4] as '1, 2 සහ 4' so TTS never runs digits together into multi-digit numbers."""
    strs = [str(n) for n in nums]
    if not strs:
        return ""
    if len(strs) == 1:
        return strs[0]
    return ", ".join(strs[:-1]) + f" සහ {strs[-1]}"


_GEMINI_BRAIN_COOLDOWN_UNTIL: float = 0.0
_GEMINI_TTS_COOLDOWN_UNTIL: float = 0.0


_SI_QTY_SPOKEN = {
    "1": "එකක්",
    "2": "දෙකක්",
    "3": "තුනක්",
    "4": "හතරක්",
    "5": "පහක්",
    "6": "හයක්",
    "7": "හතක්",
    "8": "අටක්",
    "9": "නවයක්",
    "10": "දහයක්",
}


def format_clear_polite_speech(text: str, lang: str = "si") -> str:
    """Sanitize speech text so ONLY the exact intended words are pronounced with 100% pure studio Sinhala diction."""
    s = (text or "").strip()
    if not s:
        return ""
    # Remove markdown, bullets, quotes, brackets, arrows, and emojis so TTS never speaks stray symbols
    s = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]+", " ", s)
    s = re.sub(r"[*_`~•|—–→←↑↓\"'“”‘’<>[\]{}]+", " ", s)
    # Clean parenthetical quantity like "ආප්ප (2ක්)" -> "ආප්ප 2ක්"
    s = re.sub(r"\(\s*(\d+\s*ක්)\s*\)", r" \1 ", s)
    s = re.sub(r"#\s*(\d+)", r"අංක \1", s)
    s = re.sub(r"\b(?:Rs\.?|LKR)\s*", "රුපියල් ", s, flags=re.IGNORECASE)
    s = re.sub(r"රු\.\s*", "රුපියල් ", s)
    s = re.sub(r"[×x](\d+)", r" \1ක්", s)
    s = re.sub(r"(\d+)\s*%", r"සියයට \1", s)
    if lang == "si":
        # Strip redundant English parenthetical translations inside Sinhala sentences e.g. "(Admin)" or "(Chicken Kottu)" -> ""
        # while preserving numeric ranges like "(1-8)" so they expand cleanly to "1 සිට 8 දක්වා".
        s = re.sub(r"\(\s*[A-Za-z][A-Za-z0-9 &/_'-]*\s*\)", " ", s)
        s = re.sub(r"/=", " ", s)
        s = re.sub(r"\bESP\s*32\b", "ඊ එස් පී තිස් දෙක", s, flags=re.IGNORECASE)
        s = re.sub(r"\bWi-?Fi\b", "වයි ෆයි", s, flags=re.IGNORECASE)
        s = re.sub(r"\bArUco\b", "අරුකෝ", s, flags=re.IGNORECASE)
        s = re.sub(r"\bQR\b", "කියු ආර්", s, flags=re.IGNORECASE)
        s = re.sub(r"\bAI\b", "ඒ අයි", s, flags=re.IGNORECASE)
        s = re.sub(r"\bAdmin\b", "පරිපාලක", s, flags=re.IGNORECASE)
        s = re.sub(r"\bKitchen\b", "මුළුතැන්ගෙය", s, flags=re.IGNORECASE)
        s = re.sub(r"\bID\s*(\d+)\b", r"අංක \1", s, flags=re.IGNORECASE)
        s = re.sub(r"\bTable\s*(\d+)\b", r"මේස අංක \1", s, flags=re.IGNORECASE)
        s = re.sub(r"\bOrder\b", "ඇණවුම", s, flags=re.IGNORECASE)
        s = re.sub(r"\bMenu\b", "ආහාර මෙනුව", s, flags=re.IGNORECASE)
        s = re.sub(r"\bFree\b", "නිදහස්", s, flags=re.IGNORECASE)
        s = re.sub(r"(\d+)\s*[-–]\s*(\d+)", r"\1 සිට \2 දක්වා", s)
        # Convert glued small counts "1ක්".."10ක්" into natural spoken Sinhala words ("එකක්", "දෙකක්") so TTS never stutters!
        s = re.sub(
            r"(?<!\d)(10|[1-9])\s*ක්(?![\u0D80-\u0DFF])",
            lambda m: _SI_QTY_SPOKEN.get(m.group(1), m.group(0)),
            s,
        )
        # Separate larger numbers from Sinhala suffixes ("950යි" -> "950 යි", "3ට" -> "3 ට") for crisp neural articulation
        s = re.sub(r"(\d+)(යි|ට|ක්|ක|න්)(?![\u0D80-\u0DFF])", r"\1 \2", s)
        s = re.sub(r"[/:;]+", ", ", s)
    s = re.sub(r"[()]+", " ", s)
    s = re.sub(r",\s*,+", ", ", s)
    s = re.sub(r",\s*", ", ", s)
    s = re.sub(r"\s{2,}", " ", s)
    return s.strip(" ,")


async def _edge_male_tts_ipv4_async(text: str, voice: str, out_path: Path) -> bytes:
    """100% Untouched Native 24kHz Neural Sinhala Male Voice (+0Hz pitch, +0% rate = ZERO WSOLA consonant smearing!)."""
    import socket as _sock
    import aiohttp
    import edge_tts

    for attempt in range(2):
        connector = aiohttp.TCPConnector(family=_sock.AF_INET)
        try:
            comm = edge_tts.Communicate(
                text,
                voice=voice,
                rate="+0%",
                pitch="+0Hz",
                connector=connector,
                connect_timeout=5,
            )
            await asyncio.wait_for(comm.save(str(out_path)), timeout=6.5)
            if out_path.is_file() and out_path.stat().st_size > 200:
                return out_path.read_bytes()
        except Exception:
            if attempt == 0:
                await asyncio.sleep(0.15)
        finally:
            await connector.close()
    return b""


def _gemini_native_male_tts(clean_text: str, lang: str, out_wav: Path) -> bytes:
    """Tier 1 Studio Voice: Google Gemini 2.5 Native Human Voice (Orus 24kHz WAV) reading ONLY clean_text verbatim!"""
    global _GEMINI_TTS_COOLDOWN_UNTIL

    if time.monotonic() < _GEMINI_TTS_COOLDOWN_UNTIL:
        return b""
    api_key = load_gemini_api_key()
    # gemini-2.5-flash-preview-tts is an AI Studio (AIza...) endpoint; skip on AQ. Vertex Express keys so SameeraNeural runs with 0ms delay!
    if not api_key or api_key.startswith("AQ."):
        return b""
    try:
        import base64 as _b64
        from google.genai import types as gtypes

        if not hasattr(gtypes, "SpeechConfig"):
            return b""

        try:
            client = _get_genai_client(api_key, vertex=False)
            # CRITICAL: Pass ONLY clean_text as contents so Gemini TTS NEVER speaks prompt instructions!
            resp = client.models.generate_content(
                model="gemini-2.5-flash-preview-tts",
                contents=clean_text,
                config=gtypes.GenerateContentConfig(
                    response_modalities=["AUDIO"],
                    speech_config=gtypes.SpeechConfig(
                        voice_config=gtypes.VoiceConfig(
                            prebuilt_voice_config=gtypes.PrebuiltVoiceConfig(voice_name="Orus")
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
        except Exception as inner_exc:
            logger.debug("Gemini TTS unavailable (%s); cooling down to instant SameeraNeural.", inner_exc)
            _GEMINI_TTS_COOLDOWN_UNTIL = time.monotonic() + 300.0
    except Exception as exc:
        logger.debug("Gemini native TTS error: %s", exc)
        _GEMINI_TTS_COOLDOWN_UNTIL = time.monotonic() + 300.0
    return b""


def _google_https_tts_fallback(clean_text: str, lang: str, out_mp3: Path) -> bytes:
    """Fast HTTPS IPv4 Sinhala/Tamil/English TTS fallback (<0.4s) splitting ONLY on whole words (never mid-syllable!)."""
    import urllib.parse
    import urllib.request

    tl = {"si": "si", "ta": "ta", "en": "en"}.get(lang, "si")
    words = clean_text.split()
    chunks: List[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip() if cur else w
        if len(cand) <= 175:
            cur = cand
        else:
            if cur:
                chunks.append(cur)
            cur = w[:175]
    if cur:
        chunks.append(cur)

    buf = bytearray()
    try:
        for ch in chunks[:4]:
            q = urllib.parse.urlencode({"ie": "UTF-8", "client": "gtx", "tl": tl, "q": ch})
            req = urllib.request.Request(
                f"https://translate.googleapis.com/translate_tts?{q}",
                headers={"User-Agent": "Mozilla/5.0"},
            )
            with urllib.request.urlopen(req, timeout=4.0) as resp:
                data = resp.read()
                if data and len(data) > 150:
                    buf.extend(data)
        if len(buf) > 200:
            raw = bytes(buf)
            out_mp3.write_bytes(raw)
            return raw
    except Exception as exc:
        logger.debug("Google HTTPS TTS fallback error: %s", exc)
    return b""


def synthesize_male_robot_voice(text: str, lang: str = "si", allow_gemini_tts: bool = True) -> Tuple[bytes, str, str]:
    """Synthesize crystal-clear untouched +0Hz/+0% natural human Sinhala voice (PURE_STUDIO_V12)."""
    lg = lang if lang in STRICT_MALE_VOICES else detect_language(text or "")
    clean = format_clear_polite_speech(text, lang=lg)
    if not clean:
        return b"", "audio/mpeg", "empty"

    voice = STRICT_MALE_VOICES.get(lg, "si-LK-SameeraNeural")
    TTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(f"PURE_STUDIO_V12|{lg}|{voice}|{clean}".encode("utf-8")).hexdigest()[:22]
    mp3_file = TTS_CACHE_DIR / f"{digest}.mp3"
    wav_file = TTS_CACHE_DIR / f"{digest}.wav"

    if wav_file.is_file() and wav_file.stat().st_size > 200:
        return wav_file.read_bytes(), "audio/wav", "Gemini-Live-HD"
    if mp3_file.is_file() and mp3_file.stat().st_size > 200:
        return mp3_file.read_bytes(), "audio/mpeg", "Sameera-Clear-HD"

    # Tier 1: Authentic Google Gemini 2.5 Native Human Voice (24kHz WAV) reading ONLY clean_text verbatim
    if allow_gemini_tts and load_gemini_api_key():
        g_wav = _gemini_native_male_tts(clean, lg, wav_file)
        if g_wav:
            return g_wav, "audio/wav", "Gemini-Live-HD"

    # Tier 2: Pure +0Hz/+0% Untouched Studio Neural Sinhala Male Voice (si-LK-SameeraNeural)
    try:
        data = asyncio.run(_edge_male_tts_ipv4_async(clean, voice, mp3_file))
        if data:
            return data, "audio/mpeg", "Sameera-Clear-HD"
    except Exception as exc:
        logger.warning("edge-tts IPv4 failed (%s) — trying backup TTS.", exc)

    # Tier 2.5: Word-boundary-safe Direct HTTPS IPv4 Neural Sinhala TTS
    g_mp3 = _google_https_tts_fallback(clean, lg, mp3_file)
    if g_mp3:
        return g_mp3, "audio/mpeg", "Sinhala-Neural-HTTPS"

    # Tier 3: Last-resort offline fallback ONLY for English (never run robotic espeak-ng on Sinhala!)
    if lg == "en":
        espeak_bin = shutil.which("espeak-ng") or shutil.which("espeak")
        if espeak_bin:
            try:
                proc = subprocess.run(
                    [espeak_bin, "-v", "en-us+m3", "-p", "45", "-s", "145", "-a", "190", "--stdout", clean],
                    capture_output=True,
                    timeout=4.0,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout and len(proc.stdout) > 200:
                    return proc.stdout, "audio/wav", "Offline-Fallback"
            except Exception:
                pass

    return b"", "audio/mpeg", "none"


def synthesize_tts_mp3(text: str, lang: str = "si") -> Optional[bytes]:
    """Backwards-compatible helper returning pure clear Male Voice audio bytes."""
    audio, _, _ = synthesize_male_robot_voice(text, lang=lang)
    return audio if audio else None


def split_speech_sentences(text: str) -> List[str]:
    """Split Sinhala/Tamil/English reply into clean sentence units without breaking 'රු.' or numbers."""
    raw = (text or "").strip()
    if not raw:
        return []
    protected = re.sub(r"(රු|අංක|පෙ|ප|Rs|No|Mr|Dr)\.", r"\1<DOT>", raw)
    parts = re.split(r"(?<=[.!?।])\s+", protected)
    sentences: List[str] = []
    for p in parts:
        restored = p.replace("<DOT>", ".").strip()
        if restored:
            sentences.append(restored)
    return sentences or [raw]


class SentenceSpeechQueue:
    """Non-blocking parallel sentence TTS queue (4 worker threads) & single-pass smooth studio speech."""

    def __init__(self) -> None:
        import base64 as _b64
        import queue

        self._b64 = _b64
        self._queue_mod = queue
        self.task_queue: "queue.Queue[Optional[Dict[str, object]]]" = queue.Queue()
        self.barge_in_event = threading.Event()
        self._gen_lock = threading.Lock()
        self._generation_id: int = 0
        self._workers: List[threading.Thread] = []
        for w_idx in range(4):
            w = threading.Thread(target=self._worker_loop, name=f"tts-sentence-worker-{w_idx}", daemon=True)
            w.start()
            self._workers.append(w)

    def barge_in_stop(self) -> int:
        """Immediately clear pending sentence queue (queue.queue.clear()) and signal threading.Event() stop flag."""
        with self._gen_lock:
            self._generation_id += 1
            gen = self._generation_id
        self.barge_in_event.set()
        with self.task_queue.mutex:
            for item in list(self.task_queue.queue):
                if isinstance(item, dict) and isinstance(item.get("done_evt"), threading.Event):
                    item["done_evt"].set()
            self.task_queue.queue.clear()
        return gen

    def _worker_loop(self) -> None:
        while True:
            job = self.task_queue.get()
            if job is None:
                self.task_queue.task_done()
                break
            done_evt = job.get("done_evt")
            try:
                job_gen = int(job.get("gen") or 0)
                if not self.barge_in_event.is_set() and job_gen == self._generation_id:
                    sent = str(job.get("text") or "")
                    lg = str(job.get("lang") or "si")
                    audio_bytes, mime, eng = synthesize_male_robot_voice(sent, lang=lg, allow_gemini_tts=False)
                    if not self.barge_in_event.is_set() and job_gen == self._generation_id and audio_bytes:
                        job["audio_bytes"] = audio_bytes
                        job["audio_mime"] = mime
                        job["engine"] = eng
            except Exception as exc:
                logger.debug("SentenceSpeechQueue worker error: %s", exc)
            finally:
                if isinstance(done_evt, threading.Event):
                    done_evt.set()
                self.task_queue.task_done()

    def synthesize_sentences(
        self,
        reply_text: str,
        lang: str = "si",
    ) -> Tuple[List[Dict[str, object]], bytes, str, str]:
        """Synthesize seamless single-pass studio voice for normal replies (<=320 chars), or parallel segments for long speeches."""
        gen = self.barge_in_stop()
        self.barge_in_event.clear()

        lg_use = lang if lang in STRICT_MALE_VOICES else detect_language(reply_text or "")
        full_clean = format_clear_polite_speech(reply_text, lang=lg_use)
        sentences = split_speech_sentences(full_clean)
        if not sentences:
            return [], b"", "audio/mpeg", "empty"

        # Single-pass continuous synthesis for <=320-char replies prevents Android <audio> src-swap clipping & gives natural prosody!
        if len(full_clean) <= 320 or len(sentences) == 1:
            one_bytes, one_mime, one_eng = synthesize_male_robot_voice(full_clean, lang=lg_use, allow_gemini_tts=True)
            if one_bytes and not self.barge_in_event.is_set() and gen == self._generation_id:
                seg = {
                    "index": 0,
                    "text": full_clean,
                    "words": [w for w in full_clean.split() if w],
                    "audio_b64": self._b64.b64encode(one_bytes).decode("ascii"),
                    "audio_mime": one_mime,
                    "voice_engine": one_eng,
                }
                return [seg], one_bytes, one_mime, one_eng

        jobs: List[Dict[str, object]] = []
        for idx, sent in enumerate(sentences):
            evt = threading.Event()
            job: Dict[str, object] = {
                "gen": gen,
                "index": idx,
                "text": sent,
                "lang": lang,
                "done_evt": evt,
                "audio_bytes": b"",
                "audio_mime": "audio/mpeg",
                "engine": "none",
            }
            jobs.append(job)
            self.task_queue.put(job)

        segments: List[Dict[str, object]] = []
        combined_mp3 = bytearray()
        first_bytes = b""
        first_mime = "audio/mpeg"
        first_engine = "none"

        for job in jobs:
            if self.barge_in_event.is_set() or gen != self._generation_id:
                break
            evt = job["done_evt"]
            if isinstance(evt, threading.Event):
                evt.wait(timeout=9.0)
            a_bytes = bytes(job.get("audio_bytes") or b"")
            a_mime = str(job.get("audio_mime") or "audio/mpeg")
            a_eng = str(job.get("engine") or "none")
            sent_txt = str(job["text"])
            if a_bytes:
                if not first_bytes:
                    first_bytes = a_bytes
                    first_mime = a_mime
                    first_engine = a_eng
                if a_mime == "audio/mpeg":
                    combined_mp3.extend(a_bytes)
                segments.append(
                    {
                        "index": int(job["index"]),
                        "text": sent_txt,
                        "words": [w for w in sent_txt.split() if w],
                        "audio_b64": self._b64.b64encode(a_bytes).decode("ascii"),
                        "audio_mime": a_mime,
                        "voice_engine": a_eng,
                    }
                )

        compat_bytes = bytes(combined_mp3) if combined_mp3 else first_bytes
        return segments, compat_bytes, first_mime, first_engine


speech_queue = SentenceSpeechQueue()


def _has_raspberry_pi_soundcard() -> bool:
    """Keep audio routed 100% to the Phone/Tablet Speaker by default unless ROBOT_LOCAL_SPEAKER=1 is explicitly set."""
    env_flag = os.environ.get("ROBOT_LOCAL_SPEAKER", "0").strip().lower()
    return env_flag in ("1", "true", "on", "yes")


class LocalSpeakerTTS:
    """Non-blocking Raspberry Pi hardware speaker player (USB/3.5mm/HDMI/Bluetooth) with Queue + instant Barge-In."""

    def __init__(self, enabled: Optional[bool] = None) -> None:
        import queue

        self.enabled = _has_raspberry_pi_soundcard() if enabled is None else bool(enabled)
        self._stop_event = threading.Event()
        self._q: "queue.Queue[Optional[Tuple[bytes, str]]]" = queue.Queue()
        self._proc_lock = threading.Lock()
        self._current_proc: Optional[subprocess.Popen] = None
        self._worker = threading.Thread(target=self._playback_worker, name="pi-local-speaker", daemon=True)
        self._worker.start()

    def barge_in_stop(self) -> None:
        self._stop_event.set()
        with self._q.mutex:
            self._q.queue.clear()
        with self._proc_lock:
            if self._current_proc is not None and self._current_proc.poll() is None:
                try:
                    self._current_proc.terminate()
                except Exception:
                    pass

    def play_bytes_async(self, audio_bytes: bytes, audio_mime: str = "audio/mpeg") -> None:
        if not self.enabled or not audio_bytes:
            return
        self._stop_event.clear()
        self._q.put((audio_bytes, audio_mime))

    def speak_async(self, text: str) -> None:
        if not self.enabled or not text:
            return
        self._stop_event.clear()

        def _synth_and_enqueue() -> None:
            for sent in split_speech_sentences(text):
                if self._stop_event.is_set():
                    break
                audio_bytes, mime, _ = synthesize_male_robot_voice(sent, lang=detect_language(sent))
                if audio_bytes and not self._stop_event.is_set():
                    self._q.put((audio_bytes, mime))

        threading.Thread(target=_synth_and_enqueue, daemon=True).start()

    def _playback_worker(self) -> None:
        ram_dir = Path("/dev/shm") if Path("/dev/shm").is_dir() else Path("/tmp")
        idx = 0
        while True:
            item = self._q.get()
            if item is None:
                self._q.task_done()
                break
            audio_bytes, mime = item
            tmp_path: Optional[Path] = None
            try:
                if self._stop_event.is_set() or not self.enabled:
                    continue
                ext = ".wav" if "wav" in (mime or "") else ".mp3"
                idx = (idx + 1) % 8
                tmp_path = ram_dir / f"siri_pi_spk_{idx}{ext}"
                tmp_path.write_bytes(audio_bytes)

                cmd: Optional[List[str]] = None
                if shutil.which("ffplay"):
                    cmd = ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", str(tmp_path)]
                elif ext == ".mp3" and shutil.which("mpg123"):
                    cmd = ["mpg123", "-q", str(tmp_path)]
                elif shutil.which("cvlc"):
                    cmd = ["cvlc", "--play-and-exit", "--quiet", str(tmp_path)]
                elif ext == ".wav" and shutil.which("aplay"):
                    cmd = ["aplay", "-q", str(tmp_path)]
                elif shutil.which("ffmpeg") and shutil.which("aplay"):
                    # Decode MP3 -> WAV pipe into aplay on minimal Raspberry Pi OS Lite!
                    wav_tmp = ram_dir / f"siri_pi_spk_{idx}.wav"
                    subprocess.run(
                        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(tmp_path), str(wav_tmp)],
                        timeout=4.0,
                        check=False,
                    )
                    if wav_tmp.is_file():
                        tmp_path.unlink(missing_ok=True)
                        tmp_path = wav_tmp
                        cmd = ["aplay", "-q", str(tmp_path)]

                if cmd and not self._stop_event.is_set():
                    with self._proc_lock:
                        self._current_proc = subprocess.Popen(
                            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                        )
                    self._current_proc.wait(timeout=25.0)
            except Exception as exc:
                logger.debug("LocalSpeakerTTS playback error: %s", exc)
            finally:
                with self._proc_lock:
                    self._current_proc = None
                if tmp_path is not None:
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except Exception:
                        pass
                self._q.task_done()


