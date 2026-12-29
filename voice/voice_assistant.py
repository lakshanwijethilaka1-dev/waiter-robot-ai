"""Sinhala, Singlish, and English voice command parser, gTTS audio generator, and noise-calibrated mic listener."""

from __future__ import annotations

import io
import logging
import re
import threading
from typing import Callable, Dict, Optional

logger = logging.getLogger("waiter_robot.voice")


# Number word mappings across Sinhala Unicode, Singlish, and English
TABLE_NUMBER_PATTERNS = [
    (1, [r"\b1\b", r"එක", r"පළමු", r"\bone\b", r"\bfirst\b", r"\beka\b"]),
    (2, [r"\b2\b", r"දෙක", r"දෙවන", r"\btwo\b", r"\bsecond\b", r"\bdeka\b"]),
    (3, [r"\b3\b", r"තුන", r"තෙවන", r"\bthree\b", r"\bthird\b", r"\bthuna\b", r"\btuna\b"]),
    (4, [r"\b4\b", r"හතර", r"සිව්වන", r"\bfour\b", r"\bfourth\b", r"\bhathara\b", r"\bhatara\b"]),
]

STOP_KEYWORDS = [
    r"\bstop\b",
    r"\bhalt\b",
    r"නවතින්න",
    r"නවත්වන්න",
    r"නතර",
    r"\bnawathinna\b",
    r"\bnawaththanna\b",
]

HOME_KEYWORDS = [
    r"\bkitchen\b",
    r"\bhome\b",
    r"\breturn\b",
    r"කුස්සිය",
    r"ආපසු",
    r"මුල් තැන",
    r"\bkussiya\b",
    r"\bkussiyata\b",
    r"\baapasu\b",
]

CONFIRM_PICKUP_KEYWORDS = [
    r"\bdone\b",
    r"\bthank you\b",
    r"\bthanks\b",
    r"\bconfirm\b",
    r"\bpicked up\b",
    r"ස්තූතියි",
    r"ස්තුතියි",
    r"ගත්තා",
    r"ලැබුණා",
    r"හරි",
    r"\bgaththa\b",
    r"\bhari\b",
    r"\bsthuthi\b",
]

TABLE_CONTEXT_KEYWORDS = [
    r"\btable\b",
    r"මේස",
    r"\bmesa\b",
    r"\bmesaya\b",
]


def parse_voice_command(transcript: str) -> Dict[str, object]:
    """Parse a Sinhala, Singlish, or English voice transcript into a structured robot intent."""
    cleaned = (transcript or "").strip()
    lower = cleaned.lower()

    if not cleaned:
        return {"intent": "UNKNOWN", "target_id": None, "raw": cleaned}

    for pat in STOP_KEYWORDS:
        if re.search(pat, lower):
            return {"intent": "EMERGENCY_STOP", "target_id": None, "raw": cleaned}

    for pat in HOME_KEYWORDS:
        if re.search(pat, lower):
            return {"intent": "RETURN_HOME", "target_id": 0, "raw": cleaned}

    has_table_word = any(re.search(p, lower) for p in TABLE_CONTEXT_KEYWORDS)
    for table_num, patterns in TABLE_NUMBER_PATTERNS:
        if any(re.search(p, lower) for p in patterns):
            # Accept direct number ("2" / "මේස අංක 2" / "table two")
            if has_table_word or len(lower.split()) <= 4:
                return {"intent": "GOTO_TABLE", "target_id": table_num, "raw": cleaned}

    for pat in CONFIRM_PICKUP_KEYWORDS:
        if re.search(pat, lower):
            return {"intent": "CONFIRM_PICKUP", "target_id": 0, "raw": cleaned}

    return {"intent": "UNKNOWN", "target_id": None, "raw": cleaned}


def synthesize_tts_mp3(text: str, lang: str = "si") -> Optional[bytes]:
    """Generate MP3 speech audio via gTTS so any phone/tablet speaker can play Sinhala."""
    try:
        from gtts import gTTS

        buf = io.BytesIO()
        tts = gTTS(text=text, lang=lang, slow=False)
        tts.write_to_fp(buf)
        return buf.getvalue()
    except Exception as exc:
        logger.debug("gTTS offline or failed (%s)", exc)
        return None


class LocalSpeakerTTS:
    """Optional offline pyttsx3 speaker output if an audio speaker is plugged into the Pi."""

    def __init__(self, enabled: bool = False) -> None:
        self.enabled = enabled
        self._engine = None
        self._lock = threading.Lock()
        if enabled:
            try:
                import pyttsx3

                self._engine = pyttsx3.init()
                self._engine.setProperty("rate", 155)
            except Exception as exc:
                logger.warning("Local pyttsx3 unavailable (%s)", exc)
                self.enabled = False

    def speak_async(self, text: str) -> None:
        if not self.enabled or self._engine is None:
            return

        def _worker():
            with self._lock:
                try:
                    self._engine.say(text)
                    self._engine.runAndWait()
                except Exception:
                    pass

        threading.Thread(target=_worker, daemon=True).start()


class LocalMicListener:
    """Optional USB microphone background listener using SpeechRecognition with ambient noise tuning."""

    def __init__(
        self,
        on_transcript: Callable[[str], None],
        language: str = "si-LK",
        energy_threshold: int = 350,
    ) -> None:
        self.on_transcript = on_transcript
        self.language = language
        self.energy_threshold = energy_threshold
        self._running = False
        self._thread: Optional[threading.Thread] = None

    def start(self) -> bool:
        try:
            import speech_recognition as sr
        except Exception as exc:
            logger.warning("SpeechRecognition unavailable: %s", exc)
            return False

        def _loop():
            recognizer = sr.Recognizer()
            recognizer.energy_threshold = self.energy_threshold
            recognizer.dynamic_energy_threshold = True
            try:
                with sr.Microphone() as source:
                    recognizer.adjust_for_ambient_noise(source, duration=1.5)
                    logger.info("Local USB mic calibrated (threshold=%.1f)", recognizer.energy_threshold)
                    while self._running:
                        try:
                            audio = recognizer.listen(source, timeout=3, phrase_time_limit=5)
                            text = recognizer.recognize_google(audio, language=self.language)
                            if text:
                                self.on_transcript(text)
                        except sr.WaitTimeoutError:
                            continue
                        except Exception:
                            continue
            except Exception as exc:
                logger.warning("No local USB microphone attached to Pi (%s) — using Phone/Tablet mic.", exc)
                self._running = False

        self._running = True
        self._thread = threading.Thread(target=_loop, daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._running = False
