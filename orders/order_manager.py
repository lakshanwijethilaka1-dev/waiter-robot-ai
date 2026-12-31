"""Restaurant Order Queue & 56-Item Siridevi Hotel Menu Manager."""

from __future__ import annotations

import json
from pathlib import Path
import threading
import time
from typing import Dict, List, Optional

from config import DEFAULT_MENU_FILE, ORDERS_DB_FILE


def load_full_restaurant_menu(menu_path: Path = DEFAULT_MENU_FILE) -> List[Dict[str, object]]:
    """Load all 56 Siridevi Hotel food & drink items with Sinhala, Tamil, English names & photos."""
    if menu_path.is_file():
        try:
            items = json.loads(menu_path.read_text(encoding="utf-8"))
            normalized = []
            for m in items:
                if m.get("available", True) is False:
                    continue
                price = int(m.get("price_lkr") or m.get("price") or 0)
                normalized.append(
                    {
                        "id": str(m["id"]),
                        "name": str(m.get("name") or m.get("name_en") or m["id"]),
                        "name_en": str(m.get("name") or m.get("name_en") or m["id"]),
                        "name_si": str(m.get("name_si") or m.get("name") or m["id"]),
                        "name_ta": str(m.get("name_ta") or m.get("name") or ""),
                        "price_lkr": price,
                        "price": price,
                        "category": str(m.get("category") or "Other"),
                        "photo": str(m.get("photo") or ""),
                        "available": True,
                    }
                )
            if normalized:
                return normalized
        except Exception:
            pass
    return []


class OrderManager:
    """Manages 8-table orders, external POS webhooks, WhatsApp summaries, and FIFO robot delivery queue."""

    def __init__(self, db_path: Path = ORDERS_DB_FILE) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        self.menu = load_full_restaurant_menu()
        self._next_id = 101
        self.orders: List[Dict[str, object]] = []
        self._load()

    def _load(self) -> None:
        if not self.db_path.exists():
            return
        try:
            data = json.loads(self.db_path.read_text(encoding="utf-8"))
            self.orders = data.get("orders", [])
            if self.orders:
                self._next_id = max(int(o["order_id"]) for o in self.orders) + 1
        except Exception:
            pass

    def _save(self) -> None:
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self.db_path.write_text(
                json.dumps({"orders": self.orders[-120:]}, indent=2, ensure_ascii=False),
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
            order = {
                "order_id": self._next_id,
                "table_id": int(table_id),
                "items": normalized_items,
                "total_lkr": total_lkr,
                "note": note.strip(),
                "source": source,
                "status": "READY_FOR_ROBOT" if mark_ready else "PENDING",
                "created_at": time.strftime("%H:%M:%S"),
                "updated_at": time.strftime("%H:%M:%S"),
            }
            self._next_id += 1
            self.orders.append(order)
            self._save()
            return dict(order)

    def update_status(self, order_id: int, new_status: str) -> Optional[Dict[str, object]]:
        with self._lock:
            for order in self.orders:
                if int(order["order_id"]) == int(order_id):
                    order["status"] = new_status
                    order["updated_at"] = time.strftime("%H:%M:%S")
                    self._save()
                    return dict(order)
        return None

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
            for order in self.orders:
                if int(order["table_id"]) == int(table_id) and order["status"] == "DELIVERING":
                    order["status"] = "DELIVERED"
                    order["updated_at"] = time.strftime("%H:%M:%S")
                    completed_ids.append(int(order["order_id"]))
            if completed_ids:
                self._save()
        return completed_ids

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
