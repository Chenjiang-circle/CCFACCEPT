"""User data store (planning.db). M1 only keeps global settings here; papers and
plans join it in M2. Kept apart from the collected library so source refreshes
never touch user data."""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict

PLANNING_DB = "planning.db"

DEFAULTS: Dict[str, Any] = {
    # 2027-08-31 23:59:59 Beijing time, stored in UTC.
    "default_ddl": "2027-08-31T15:59:59Z",
    "update_interval_hours": 24,
    "display_timezone": "UTC+8",
}

_VALIDATORS = {
    "update_interval_hours": lambda v: isinstance(v, (int, float)) and 1 <= v <= 24 * 30,
    "default_ddl": lambda v: isinstance(v, str) and len(v) == 20 and v.endswith("Z"),
}


class Settings:
    def __init__(self, data_dir: Path):
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(Path(data_dir) / PLANNING_DB), timeout=30,
                                     check_same_thread=False)
        self._lock = threading.Lock()
        with self._conn:
            self._conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")

    def all(self) -> Dict[str, Any]:
        out = dict(DEFAULTS)
        with self._lock:
            for k, v in self._conn.execute("SELECT key, value FROM settings"):
                if k in DEFAULTS:
                    out[k] = json.loads(v)
        return out

    def get(self, key: str) -> Any:
        return self.all()[key]

    def update(self, changes: Dict[str, Any]) -> Dict[str, Any]:
        for k, v in changes.items():
            if k not in DEFAULTS:
                raise ValueError("unknown setting: " + k)
            check = _VALIDATORS.get(k)
            if check and not check(v):
                raise ValueError("invalid value for " + k)
        with self._lock, self._conn:
            for k, v in changes.items():
                self._conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)",
                                   (k, json.dumps(v)))
        return self.all()
