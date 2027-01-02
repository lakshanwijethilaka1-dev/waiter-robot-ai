"""Restaurant Order Queue & 56-Item Siridevi Hotel Menu Manager."""

from __future__ import annotations

import json
from pathlib import Path
import threading
import time
from typing import Dict, List, Optional

from config import DATA_DIR, DEFAULT_MENU_FILE, ORDERS_DB_FILE

CUSTOM_MENU_FILE = DATA_DIR / "custom_menu.json"


def _read_raw_menu_records(menu_path: Optional[Path] = None) -> List[Dict[str, object]]:
    target = menu_path if menu_path is not None else (CUSTOM_MENU_FILE if CUSTOM_MENU_FILE.is_file() else DEFAULT_MENU_FILE)
    if target.is_file():
        try:
            items = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(items, list):
                out: List[Dict[str, object]] = []
                for m in items:
                    if not isinstance(m, dict) or not m.get("id"):
                        continue
                    price = int(m.get("price_lkr") if m.get("price_lkr") is not None else (m.get("price") or 0))
                    avail = bool(m.get("available", True))
                    name_en = str(m.get("name_en") or m.get("name") or m["id"]).strip()
                    name_si = str(m.get("name_si") or name_en).strip()
                    out.append(
                        {
                            "id": str(m["id"]).strip(),
                            "name": name_en,
                            "name_en": name_en,
                            "name_si": name_si,
                            "name_ta": str(m.get("name_ta") or name_en).strip(),
                            "price_lkr": price,
                            "price": price,
                            "category": str(m.get("category") or "Other").strip(),
                            "photo": str(m.get("photo") or "/static/foods/chicken_kottu.jpg").strip(),
                            "available": avail,
                        }
                    )
                if out:
                    return out
        except Exception:
            pass
    return []


def load_full_restaurant_menu(menu_path: Optional[Path] = None) -> List[Dict[str, object]]:
    """Load available Siridevi Hotel food & drink items (prefers Admin-edited custom_menu.json when present)."""
    return [m for m in _read_raw_menu_records(menu_path) if m.get("available", True) is not False]


CATEGORY_META_SI: Dict[str, Dict[str, str]] = {
    "Rice & Curry": {"title_si": "බත් සහ ව්‍යංජන", "icon": "🍛"},
    "Kottu": {"title_si": "කොත්තු වර්ග", "icon": "🥘"},
    "Fried Rice": {"title_si": "ෆ්‍රයිඩ් රයිස් වර්ග", "icon": "🍚"},
    "Noodles": {"title_si": "නූඩ්ල්ස් වර්ග", "icon": "🍜"},
    "Roti & Hoppers": {"title_si": "රොටි, ආප්ප සහ තෝසේ", "icon": "🥞"},
    "Curries": {"title_si": "ව්‍යංජන සහ කරි වර්ග", "icon": "🍲"},
    "Short Eats": {"title_si": "කෙටි කෑම වර්ග", "icon": "🥟"},
    "Buns & Subs": {"title_si": "බන් සහ සබ්මැරීන්", "icon": "🍔"},
    "Drinks": {"title_si": "බීම වර්ග", "icon": "🥤"},
}

CATEGORY_DISPLAY_ORDER: List[str] = [
    "Rice & Curry",
    "Kottu",
    "Fried Rice",
    "Noodles",
    "Roti & Hoppers",
    "Curries",
    "Short Eats",
    "Buns & Subs",
    "Drinks",
]


class OrderManager:
    """Manages 8-table orders, live Admin Menu CRUD (names, photos, prices), and FIFO robot delivery queue."""

    def __init__(self, db_path: Path = ORDERS_DB_FILE, menu_file: Optional[Path] = None) -> None:
        self.db_path = db_path
        self.custom_menu_file = menu_file or CUSTOM_MENU_FILE
        self._lock = threading.RLock()
        self.all_menu_records: List[Dict[str, object]] = _read_raw_menu_records(
            self.custom_menu_file if self.custom_menu_file.is_file() else DEFAULT_MENU_FILE
        )
        self.menu: List[Dict[str, object]] = [m for m in self.all_menu_records if m.get("available", True) is not False]
        self._next_id = 101
        self.orders: List[Dict[str, object]] = []
        self.occupied_tables: set[int] = set()
        self._load()

    def _save_menu(self) -> None:
        self.custom_menu_file.parent.mkdir(parents=True, exist_ok=True)
        self.custom_menu_file.write_text(
            json.dumps(self.all_menu_records, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        self.menu = [m for m in self.all_menu_records if m.get("available", True) is not False]

    def list_admin_menu(self) -> List[Dict[str, object]]:
        with self._lock:
            return [dict(m) for m in self.all_menu_records]

    def upsert_menu_item(self, payload: Dict[str, object]) -> Dict[str, object]:
        """Add a new menu item or update an existing item's Sinhala/English name, price, category, photo, or availability."""
        import re as _re

        name_si = str(payload.get("name_si") or "").strip()
        name_en = str(payload.get("name_en") or payload.get("name") or name_si).strip()
        if not name_si and not name_en:
            raise ValueError("ආහාරයේ නම ඇතුළත් කරන්න.")
        if not name_si:
            name_si = name_en
        price = max(0, int(float(payload.get("price_lkr") if payload.get("price_lkr") is not None else (payload.get("price") or 0))))
        category = str(payload.get("category") or "Short Eats").strip() or "Short Eats"
        raw_photo = str(payload.get("photo") or payload.get("image") or "").strip()
        photo = raw_photo or "/static/foods/chicken_kottu.jpg"
        available = bool(payload.get("available", True))
        raw_id = str(payload.get("id") or "").strip()
        if not raw_id:
            slug_base = _re.sub(r"[^a-z0-9]+", "_", name_en.lower()).strip("_")
            raw_id = slug_base if len(slug_base) >= 3 else f"item_{int(time.time())}"

        record = {
            "id": raw_id,
            "name": name_en,
            "name_en": name_en,
            "name_si": name_si,
            "name_ta": str(payload.get("name_ta") or name_en).strip(),
            "price_lkr": price,
            "price": price,
            "category": category,
            "photo": photo,
            "available": available,
        }

        with self._lock:
            replaced = False
            for idx, existing in enumerate(self.all_menu_records):
                if str(existing.get("id")) == raw_id:
                    if not raw_photo and existing.get("photo"):
                        record["photo"] = str(existing["photo"])
                    self.all_menu_records[idx] = record
                    replaced = True
                    break
            if not replaced:
                self.all_menu_records.append(record)
            self._save_menu()
            return dict(record)

    def delete_menu_item(self, item_id: str) -> bool:
        clean_id = (item_id or "").strip()
        with self._lock:
            before = len(self.all_menu_records)
            self.all_menu_records = [m for m in self.all_menu_records if str(m.get("id")) != clean_id]
            changed = len(self.all_menu_records) < before
            if changed:
                self._save_menu()
            return changed

    def get_categorized_menu(self, filter_query: str = "") -> List[Dict[str, object]]:
        """Return all 56 menu items grouped cleanly into Sinhala categories with spoken narration strings."""
        q = (filter_query or "").strip().lower()
        seen_cats = list(CATEGORY_DISPLAY_ORDER)
        for m in self.menu:
            c = str(m.get("category") or "Other")
            if c not in seen_cats:
                seen_cats.append(c)

        groups: List[Dict[str, object]] = []
        for cat in seen_cats:
            meta = CATEGORY_META_SI.get(cat, {"title_si": cat, "icon": "🍽️"})
            title_si = meta["title_si"]
            cat_items = [
                m
                for m in self.menu
                if str(m.get("category") or "Other") == cat
                and (
                    not q
                    or q in str(m.get("name_si", "")).lower()
                    or q in str(m.get("name_en", "")).lower()
                    or q in cat.lower()
                    or q in title_si.lower()
                )
            ]
            if not cat_items:
                continue
            spoken_items = [f"{it['name_si']} රුපියල් {it['price_lkr']} යි" for it in cat_items]
            if len(spoken_items) > 1:
                narration_si = f"{title_si} කාණ්ඩයේ, " + ", ".join(spoken_items[:-1]) + f", සහ {spoken_items[-1]}."
            else:
                narration_si = f"{title_si} කාණ්ඩයේ, {spoken_items[0]}."
            groups.append(
                {
                    "category": cat,
                    "slug": cat.lower().replace("&", "and").replace(" ", "_"),
                    "title_si": title_si,
                    "icon": meta["icon"],
                    "count": len(cat_items),
                    "items": cat_items,
                    "narration_si": narration_si,
                }
            )
        return groups

    def _load(self) -> None:
        if not self.db_path.exists():
            return
        try:
            data = json.loads(self.db_path.read_text(encoding="utf-8"))
            self.orders = data.get("orders", [])
            self.occupied_tables = {
                int(t) for t in (data.get("occupied_tables") or []) if int(t) in range(1, 9)
            }
            if self.orders:
                self._next_id = max(int(o["order_id"]) for o in self.orders) + 1
        except Exception:
            pass

    def _save(self) -> None:
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self.db_path.write_text(
                json.dumps(
                    {
                        "orders": self.orders[-120:],
                        "occupied_tables": sorted(self.occupied_tables),
                    },
                    indent=2,
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except Exception:
            pass

    def create_order(
        self,
        table_id: int,
        items: List[Dict[str, object]],
        note: str = "",
        source: str = "qr_menu",
        mark_ready: bool = False,
    ) -> Dict[str, object]:
        """Create an order for Tables 1..8 from Voice AI, QR Menu, Robot Screen, or Webhook."""
        if int(table_id) not in range(1, 9):
            raise ValueError(f"Invalid table_id {table_id} (expected 1..8).")
        if not items:
            raise ValueError("Order must contain at least one item.")

        normalized_items = []
        total_lkr = 0
        menu_by_id = {m["id"]: m for m in self.menu}
        for raw in items:
            qty = max(1, int(raw.get("qty", 1)))
            item_id = str(raw.get("id", "")).strip()
            meta = menu_by_id.get(item_id)
            if meta is None and raw.get("name"):
                # Try matching by Sinhala or English name
                cand_low = str(raw["name"]).strip().lower()
                meta = next(
                    (
                        m
                        for m in self.menu
                        if m["name_si"].lower() == cand_low
                        or m["name_en"].lower() == cand_low
                        or m["id"].lower() == cand_low
                    ),
                    None,
                )
            name_si = str((meta["name_si"] if meta else raw.get("name")) or item_id or "ආහාරය")
            name_en = str((meta["name_en"] if meta else raw.get("name")) or name_si)
            price = int(raw.get("price_lkr") or raw.get("price") or (meta["price_lkr"] if meta else 0))
            total_lkr += price * qty
            normalized_items.append(
                {
                    "id": (meta["id"] if meta else item_id) or name_en.lower().replace(" ", "_"),
                    "name": name_si,
                    "name_si": name_si,
                    "name_en": name_en,
                    "qty": qty,
                    "price_lkr": price,
                }
            )

        with self._lock:
            now_mono = time.monotonic()
            order = {
                "order_id": self._next_id,
                "table_id": int(table_id),
                "items": normalized_items,
                "total_lkr": total_lkr,
                "note": note.strip(),
                "source": source,
                "sent_to": ["ADMIN", "KITCHEN"],
                "admin_received": True,
                "kitchen_received": True,
                "status": "READY_FOR_ROBOT" if mark_ready else "PENDING",
                "created_at": time.strftime("%H:%M:%S"),
                "updated_at": time.strftime("%H:%M:%S"),
                "created_mono": now_mono,
                "delivered_mono": None,
            }
            self._next_id += 1
            self.orders.append(order)
            self.occupied_tables.add(int(table_id))
            self._save()
            return dict(order)

    def update_status(self, order_id: int, new_status: str) -> Optional[Dict[str, object]]:
        with self._lock:
            for order in self.orders:
                if int(order["order_id"]) == int(order_id):
                    order["status"] = new_status
                    order["updated_at"] = time.strftime("%H:%M:%S")
                    if new_status == "CANCELLED":
                        tbl = int(order["table_id"])
                        still_active = any(
                            int(o["table_id"]) == tbl and o["status"] not in ("DELIVERED", "CANCELLED")
                            for o in self.orders
                        )
                        if not still_active:
                            self.occupied_tables.discard(tbl)
                    self._save()
                    return dict(order)
        return None

    def set_table_occupied(self, table_id: int, occupied: bool) -> Dict[str, object]:
        """Mark Table 1..8 as occupied (guest seated) or free (table cleared)."""
        tbl = int(table_id)
        if tbl not in range(1, 9):
            raise ValueError(f"Invalid table_id {table_id} (expected 1..8).")
        with self._lock:
            if occupied:
                self.occupied_tables.add(tbl)
            else:
                self.occupied_tables.discard(tbl)
                # Also mark any lingering DELIVERED/active state cleared if staff explicitly freed the table
                for o in self.orders:
                    if int(o["table_id"]) == tbl and o["status"] not in ("DELIVERED", "CANCELLED"):
                        o["status"] = "DELIVERED"
                        o["updated_at"] = time.strftime("%H:%M:%S")
            self._save()
            return self.get_table_availability()

    def get_table_availability(self) -> Dict[str, object]:
        """Return live Free vs Occupied status for all 8 restaurant tables."""
        with self._lock:
            active_by_table: Dict[int, List[int]] = {t: [] for t in range(1, 9)}
            for o in self.orders:
                tbl = int(o["table_id"])
                if tbl in active_by_table and o["status"] not in ("DELIVERED", "CANCELLED"):
                    active_by_table[tbl].append(int(o["order_id"]))

            tables_info: List[Dict[str, object]] = []
            free_tables: List[int] = []
            busy_tables: List[int] = []
            for t in range(1, 9):
                is_busy = (t in self.occupied_tables) or bool(active_by_table[t])
                if is_busy:
                    busy_tables.append(t)
                else:
                    free_tables.append(t)
                tables_info.append(
                    {
                        "table_id": t,
                        "free": not is_busy,
                        "status": "FREE" if not is_busy else "OCCUPIED",
                        "active_order_ids": active_by_table[t],
                    }
                )
            return {
                "tables": tables_info,
                "free_tables": free_tables,
                "occupied_tables": busy_tables,
                "recommended_table": free_tables[0] if free_tables else None,
            }

    def mark_table_latest_ready(self, table_id: int) -> Optional[Dict[str, object]]:
        """Allow chef voice command ('මේස 2 කෑම ලෑස්තියි යවන්න') to ready the active order for table_id."""
        with self._lock:
            for order in reversed(self.orders):
                if int(order["table_id"]) == int(table_id) and order["status"] in ("PENDING", "PREPARING"):
                    order["status"] = "READY_FOR_ROBOT"
                    order["updated_at"] = time.strftime("%H:%M:%S")
                    self._save()
                    return dict(order)
        return None

    def pop_next_ready_order(self) -> Optional[Dict[str, object]]:
        with self._lock:
            for order in self.orders:
                if order["status"] == "READY_FOR_ROBOT":
                    order["status"] = "DELIVERING"
                    order["updated_at"] = time.strftime("%H:%M:%S")
                    self._save()
                    return dict(order)
        return None

    def complete_delivering_for_table(self, table_id: int) -> List[int]:
        completed_ids: List[int] = []
        with self._lock:
            now_mono = time.monotonic()
            for order in self.orders:
                if int(order["table_id"]) == int(table_id) and order["status"] == "DELIVERING":
                    order["status"] = "DELIVERED"
                    order["updated_at"] = time.strftime("%H:%M:%S")
                    order["delivered_mono"] = now_mono
                    completed_ids.append(int(order["order_id"]))
            if completed_ids:
                self._save()
        return completed_ids

    def has_ready_orders(self) -> bool:
        with self._lock:
            return any(o["status"] == "READY_FOR_ROBOT" for o in self.orders)

    def advance_autonomous_orders(
        self,
        now_mono: Optional[float] = None,
        auto_prep_sec: float = 0.0,
        auto_release_sec: float = 1800.0,
    ) -> List[Dict[str, object]]:
        """Autonomously progress kitchen orders (PENDING -> PREPARING -> READY_FOR_ROBOT) and auto-free finished tables."""
        t = time.monotonic() if now_mono is None else now_mono
        newly_ready: List[Dict[str, object]] = []
        changed = False
        with self._lock:
            if auto_prep_sec > 0:
                for o in self.orders:
                    st = str(o.get("status") or "")
                    if st not in ("PENDING", "PREPARING"):
                        continue
                    c_mono = o.get("created_mono")
                    if c_mono is None:
                        o["created_mono"] = t
                        continue
                    age = t - float(c_mono)
                    if age >= auto_prep_sec:
                        o["status"] = "READY_FOR_ROBOT"
                        o["updated_at"] = time.strftime("%H:%M:%S")
                        newly_ready.append(dict(o))
                        changed = True
                    elif st == "PENDING" and age >= auto_prep_sec * 0.35:
                        o["status"] = "PREPARING"
                        o["updated_at"] = time.strftime("%H:%M:%S")
                        changed = True

            if auto_release_sec > 0 and self.occupied_tables:
                for tbl in list(self.occupied_tables):
                    tbl_orders = [o for o in self.orders if int(o["table_id"]) == tbl]
                    if not tbl_orders:
                        continue
                    has_active = any(o["status"] not in ("DELIVERED", "CANCELLED") for o in tbl_orders)
                    if has_active:
                        continue
                    deliv_times = [float(o["delivered_mono"]) for o in tbl_orders if o.get("delivered_mono") is not None]
                    if deliv_times and (t - max(deliv_times)) >= auto_release_sec:
                        self.occupied_tables.discard(tbl)
                        changed = True

            if changed:
                self._save()
        return newly_ready

    def list_orders(self, active_only: bool = False) -> List[Dict[str, object]]:
        with self._lock:
            if active_only:
                return [
                    dict(o)
                    for o in reversed(self.orders)
                    if o["status"] not in ("DELIVERED", "CANCELLED")
                ]
            return [dict(o) for o in reversed(self.orders[-50:])]

    def queue_summary(self) -> Dict[str, object]:
        with self._lock:
            ready = [o for o in self.orders if o["status"] == "READY_FOR_ROBOT"]
            delivering = [o for o in self.orders if o["status"] == "DELIVERING"]
            pending = [o for o in self.orders if o["status"] in ("PENDING", "PREPARING")]
            return {
                "pending_count": len(pending),
                "ready_count": len(ready),
                "delivering": dict(delivering[0]) if delivering else None,
                "next_ready_table": int(ready[0]["table_id"]) if ready else None,
            }
