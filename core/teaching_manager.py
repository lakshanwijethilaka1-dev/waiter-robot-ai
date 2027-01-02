"""Persistent Robot Teaching Mode Manager (Custom Q&A Knowledge, Welcome Speech, and Taught Motor Routes).

Allows restaurant admins on /admin to teach Robot Siri:
  1. Custom Question / Voice Trigger -> Exact Spoken Sinhala/English Answer + optional UI/Table Action
  2. Custom Spoken Welcome Greeting
  3. Taught Step-by-Step Motor Routes (Record D-Pad movements & Replay to Tables 1..8 / Kitchen / Bar)
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import threading
import time
from typing import Callable, Dict, List, Optional

from config import DATA_DIR
from voice.voice_assistant import normalize_sinhala_phonetic

TEACHINGS_DB_FILE = DATA_DIR / "robot_teachings.json"

DEFAULT_WELCOME_SI = (
    "ආයුබෝවන්, සිරිදේවි හෝටලයට ඔබව සාදරයෙන් පිළිගන්නවා. මම සිරි. "
    "කෑම ඇණවුම් කරන්න වගේම, ඔබ කැමති ඕනෑම දෙයක් ගැන මාත් එක්ක නිදහසේ කතා කරන්න පුළුවන්."
)


class RobotTeachingManager:
    """Thread-safe store for Admin-taught Q&A responses, custom greeting, and taught motor routes."""

    def __init__(self, db_path: Path = TEACHINGS_DB_FILE) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        self.welcome_si: str = DEFAULT_WELCOME_SI
        self.qa_rules: List[Dict[str, object]] = []
        self.taught_routes: Dict[str, Dict[str, object]] = {}
        self._next_rule_id: int = 1
        self._load()

    def _load(self) -> None:
        if not self.db_path.is_file():
            return
        try:
            data = json.loads(self.db_path.read_text(encoding="utf-8"))
            if isinstance(data.get("welcome_si"), str) and data["welcome_si"].strip():
                self.welcome_si = data["welcome_si"].strip()
            self.qa_rules = list(data.get("qa_rules") or [])
            self.taught_routes = dict(data.get("taught_routes") or {})
            if self.qa_rules:
                self._next_rule_id = max(int(r.get("id") or 0) for r in self.qa_rules) + 1
        except Exception:
            pass

    def _save(self) -> None:
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self.db_path.write_text(
                json.dumps(
                    {
                        "welcome_si": self.welcome_si,
                        "qa_rules": self.qa_rules,
                        "taught_routes": self.taught_routes,
                    },
                    indent=2,
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except Exception:
            pass

    def get_all(self) -> Dict[str, object]:
        with self._lock:
            return {
                "ok": True,
                "welcome_si": self.welcome_si,
                "qa_rules": list(self.qa_rules),
                "taught_routes": dict(self.taught_routes),
            }

    def set_welcome_greeting(self, text: str) -> str:
        clean = (text or "").strip() or DEFAULT_WELCOME_SI
        with self._lock:
            self.welcome_si = clean
            self._save()
            return self.welcome_si

    def upsert_qa_rule(
        self,
        trigger: str,
        answer_si: str,
        action: str = "NONE",
        target_table: Optional[int] = None,
        rule_id: Optional[int] = None,
        enabled: bool = True,
    ) -> Dict[str, object]:
        trig_clean = (trigger or "").strip()
        ans_clean = (answer_si or "").strip()
        if not trig_clean or not ans_clean:
            raise ValueError("ප්‍රශ්නය/විධානය සහ පිළිතුර යන දෙකම ඇතුළත් කරන්න.")

        triggers = [p.strip() for p in re.split(r"[,|\n;]+", trig_clean) if p.strip()]
        act_clean = (action or "NONE").strip().upper()
        tbl_val = int(target_table) if target_table in range(0, 10) else None

        with self._lock:
            if rule_id is not None:
                for r in self.qa_rules:
                    if int(r.get("id") or 0) == int(rule_id):
                        r["trigger"] = trig_clean
                        r["triggers"] = triggers
                        r["answer_si"] = ans_clean
                        r["action"] = act_clean
                        r["target_table"] = tbl_val
                        r["enabled"] = bool(enabled)
                        r["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        self._save()
                        return dict(r)

            rule = {
                "id": self._next_rule_id,
                "trigger": trig_clean,
                "triggers": triggers,
                "answer_si": ans_clean,
                "action": act_clean,
                "target_table": tbl_val,
                "enabled": bool(enabled),
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            self._next_rule_id += 1
            self.qa_rules.insert(0, rule)
            self._save()
            return dict(rule)

    def delete_qa_rule(self, rule_id: int) -> bool:
        with self._lock:
            before = len(self.qa_rules)
            self.qa_rules = [r for r in self.qa_rules if int(r.get("id") or 0) != int(rule_id)]
            changed = len(self.qa_rules) < before
            if changed:
                self._save()
            return changed

    def match_taught_rule(self, transcript: str) -> Optional[Dict[str, object]]:
        """Match spoken customer question/command against Admin-taught rules (phonetic Sinhala/Singlish/English)."""
        norm_in = normalize_sinhala_phonetic((transcript or "").strip()).strip("?!., ")
        if len(norm_in) < 2:
            return None
        in_tokens = [w for w in norm_in.split() if len(w) >= 2]

        with self._lock:
            best_rule: Optional[Dict[str, object]] = None
            best_score: float = 0.0
            for r in self.qa_rules:
                if not r.get("enabled", True):
                    continue
                phrases = list(r.get("triggers") or [r.get("trigger", "")])
                for ph in phrases:
                    norm_ph = normalize_sinhala_phonetic(str(ph)).strip("?!., ")
                    if not norm_ph:
                        continue
                    if norm_ph == norm_in:
                        return dict(r)
                    if len(norm_ph) >= 3 and (norm_ph in norm_in or (len(norm_in) >= 4 and norm_in in norm_ph)):
                        score = len(norm_ph) / max(len(norm_in), 1)
                        if score + 0.5 > best_score:
                            best_score = score + 0.5
                            best_rule = r
                    else:
                        ph_tokens = [w for w in norm_ph.split() if len(w) >= 2]
                        if ph_tokens and in_tokens:
                            overlap = sum(1 for w in ph_tokens if w in in_tokens)
                            ratio = overlap / len(ph_tokens)
                            if ratio >= 0.75 and ratio > best_score:
                                best_score = ratio
                                best_rule = r
            return dict(best_rule) if best_rule is not None else None

    def taught_facts_summary(self) -> str:
        with self._lock:
            active = [r for r in self.qa_rules if r.get("enabled", True)][:20]
            if not active:
                return ""
            return " | ".join(f"Q:{r['trigger']} => A:{r['answer_si']}" for r in active)

    def save_taught_route(
        self,
        station_id: int,
        name_si: str,
        steps: List[Dict[str, object]],
    ) -> Dict[str, object]:
        cleaned_steps: List[Dict[str, object]] = []
        for s in steps:
            d = str(s.get("dir") or s.get("direction") or "").strip().lower()
            if d not in ("forward", "backward", "left", "right", "stop"):
                continue
            dur = round(max(0.15, min(15.0, float(s.get("duration_sec") or 0.8))), 2)
            spd = round(max(0.25, min(1.0, float(s.get("speed") or 0.48))), 2)
            cleaned_steps.append({"dir": d, "speed": spd, "duration_sec": dur})
        if not cleaned_steps:
            raise ValueError("අවම වශයෙන් එක් ගමන් පියවරක්වත් පටිගත කරන්න.")

        key = str(int(station_id))
        route_obj = {
            "station_id": int(station_id),
            "name_si": (name_si or f"මේස අංක {station_id}").strip(),
            "steps": cleaned_steps,
            "total_sec": round(sum(float(x["duration_sec"]) for x in cleaned_steps), 2),
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        with self._lock:
            self.taught_routes[key] = route_obj
            self._save()
        return route_obj

    def delete_taught_route(self, station_id: int) -> bool:
        key = str(int(station_id))
        with self._lock:
            if key in self.taught_routes:
                del self.taught_routes[key]
                self._save()
                return True
            return False

    def replay_route_async(
        self,
        station_id: int,
        drive_fn: Callable[[str, float], object],
        should_abort_fn: Optional[Callable[[], bool]] = None,
    ) -> Optional[Dict[str, object]]:
        key = str(int(station_id))
        with self._lock:
            route = self.taught_routes.get(key)
        if not route:
            return None

        steps = list(route.get("steps") or [])

        def _runner() -> None:
            try:
                for st in steps:
                    if should_abort_fn and should_abort_fn():
                        break
                    d = str(st["dir"])
                    spd = float(st.get("speed") or 0.48)
                    dur = float(st.get("duration_sec") or 0.8)
                    drive_fn(d, spd)
                    end_t = time.monotonic() + dur
                    while time.monotonic() < end_t:
                        if should_abort_fn and should_abort_fn():
                            drive_fn("stop", 0.0)
                            return
                        time.sleep(0.08)
            finally:
                drive_fn("stop", 0.0)

        threading.Thread(target=_runner, name=f"taught-route-{station_id}", daemon=True).start()
        return dict(route)
