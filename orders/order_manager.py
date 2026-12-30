"""Restaurant Order Queue & Webhook Manager connecting customer tables, kitchen, and robot."""

from __future__ import annotations

import json
from pathlib import Path
import threading
import time
from typing import Dict, List, Optional

from config import ORDERS_DB_FILE


DEFAULT_MENU: List[Dict[str, object]] = [
    {"id": "rice_curry", "name_si": "ශ්‍රී ලාංකික බත් සහ ව්‍යංජන", "name_en": "Sri Lankan Rice & Curry", "price_lkr": 850, "icon": "🍛"},
    {"id": "chicken_kottu", "name_si": "චිකන් කොත්තු", "name_en": "Chicken Kottu", "price_lkr": 1100, "icon": "🥘"},
    {"id": "seafood_fried_rice", "name_si": "සීෆුඩ් ෆ්‍රයිඩ් රයිස්", "name_en": "Seafood Fried Rice", "price_lkr": 1350, "icon": "🍚"},
    {"id": "egg_hoppers", "name_si": "බිත්තර ආප්ප (3)", "name_en": "Egg Hoppers (Set of 3)", "price_lkr": 550, "icon": "🥞"},
    {"id": "fresh_lime", "name_si": "නැවුම් දෙහි බීම", "name_en": "Fresh Lime Juice", "price_lkr": 380, "icon": "🍹"},
    {"id": "ceylon_tea", "name_si": "සිලෝන් කිරි තේ", "name_en": "Ceylon Milk Tea", "price_lkr": 250, "icon": "☕"},
]


class OrderManager:
    """Manages table orders, external POS webhooks, and FIFO robot delivery scheduling."""

    def __init__(self, db_path: Path = ORDERS_DB_FILE) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        self.menu = list(DEFAULT_MENU)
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
                json.dumps({"orders": self.orders[-100:]}, indent=2, ensure_ascii=False),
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
        """Create an order from Customer QR Menu, Robot Tablet Screen, or External POS Webhook."""
        if table_id not in (1, 2, 3, 4):
            raise ValueError(f"Invalid table_id {table_id} (expected 1..4).")
        if not items:
            raise ValueError("Order must contain at least one item.")

        normalized_items = []
        total_lkr = 0
        menu_by_id = {m["id"]: m for m in self.menu}
        for raw in items:
            qty = max(1, int(raw.get("qty", 1)))
            item_id = str(raw.get("id", ""))
            meta = menu_by_id.get(item_id)
            name = str(raw.get("name") or (meta["name_si"] if meta else item_id or "Item"))
            price = int(raw.get("price_lkr", meta["price_lkr"] if meta else 0))
            total_lkr += price * qty
            normalized_items.append(
                {
                    "id": item_id or name.lower().replace(" ", "_"),
                    "name": name,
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
        """Update order status: PENDING -> PREPARING -> READY_FOR_ROBOT -> DELIVERING -> DELIVERED | CANCELLED."""
        with self._lock:
            for order in self.orders:
                if int(order["order_id"]) == int(order_id):
                    order["status"] = new_status
                    order["updated_at"] = time.strftime("%H:%M:%S")
                    self._save()
                    return dict(order)
        return None

    def pop_next_ready_order(self) -> Optional[Dict[str, object]]:
        """Claim the oldest READY_FOR_ROBOT order and mark it DELIVERING."""
        with self._lock:
            for order in self.orders:
                if order["status"] == "READY_FOR_ROBOT":
                    order["status"] = "DELIVERING"
                    order["updated_at"] = time.strftime("%H:%M:%S")
                    self._save()
                    return dict(order)
        return None

    def complete_delivering_for_table(self, table_id: int) -> List[int]:
        """Mark active DELIVERING order(s) for table_id as DELIVERED when customer takes food."""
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
            return [dict(o) for o in reversed(self.orders[-40:])]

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
