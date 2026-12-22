"""Papers, plans, candidate selections and view state (planning.db).

Kept apart from the collected library so a data refresh never touches user plans.
SQL stays compatible with SQLite 3.7.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Dict, List, Optional

from collector.timeutil import now_iso

from .settings import PLANNING_DB

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS paper (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, ddl TEXT NOT NULL,
        current_plan_id INTEGER, smart_filter INTEGER NOT NULL DEFAULT 0, view_json TEXT,
        sort_order INTEGER NOT NULL DEFAULT 0, created_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS plan (
        id INTEGER PRIMARY KEY AUTOINCREMENT, paper_id INTEGER NOT NULL, name TEXT NOT NULL,
        mode TEXT NOT NULL DEFAULT 'abstract', sort_order INTEGER NOT NULL DEFAULT 0,
        created_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS plan_item (
        plan_id INTEGER NOT NULL, position INTEGER NOT NULL, opportunity_id TEXT NOT NULL,
        PRIMARY KEY (plan_id, position))""",
    """CREATE TABLE IF NOT EXISTS candidate (
        paper_id INTEGER NOT NULL, opportunity_id TEXT NOT NULL, added_at TEXT,
        PRIMARY KEY (paper_id, opportunity_id))""",
    """CREATE TABLE IF NOT EXISTS visibility (
        paper_id INTEGER NOT NULL, opportunity_id TEXT NOT NULL, mode TEXT NOT NULL,
        PRIMARY KEY (paper_id, opportunity_id))""",
    """CREATE TABLE IF NOT EXISTS plan_undo (
        plan_id INTEGER PRIMARY KEY, items_json TEXT NOT NULL, label TEXT, at TEXT)""",
    """CREATE TABLE IF NOT EXISTS app_state (key TEXT PRIMARY KEY, value TEXT)""",
]

MODES = ("abstract", "full")
MAX_NAME = 80


class NotFound(Exception):
    pass


def _name(value, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(what + "名称不能为空")
    return value.strip()[:MAX_NAME]


def _ddl(value) -> str:
    if not (isinstance(value, str) and len(value) == 20 and value.endswith("Z")):
        raise ValueError("invalid ddl")
    return value


class Planning:
    def __init__(self, data_dir: Path):
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(Path(data_dir) / PLANNING_DB), timeout=30,
                                     check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self._conn:
            for stmt in SCHEMA:
                self._conn.execute(stmt)

    # ---------------------------------------------------------------- papers
    def ensure_paper(self, default_ddl: str) -> int:
        """Return the current paper id, creating a first paper with one plan if needed."""
        with self.lock:
            row = self._conn.execute("SELECT value FROM app_state WHERE key='current_paper'").fetchone()
            if row and self._conn.execute("SELECT 1 FROM paper WHERE id=?", (int(row[0]),)).fetchone():
                return int(row[0])
            first = self._conn.execute("SELECT id FROM paper ORDER BY sort_order, id LIMIT 1").fetchone()
            if first:
                pid = first[0]
            else:
                pid = self.create_paper("我的论文", default_ddl)
            self._set_state("current_paper", str(pid))
            return pid

    def create_paper(self, name: str, ddl: str) -> int:
        with self.lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO paper(name, ddl, created_at, sort_order) VALUES (?,?,?, "
                "(SELECT COALESCE(MAX(sort_order), 0) + 1 FROM paper))",
                (_name(name, "论文"), _ddl(ddl), now_iso()))
            pid = cur.lastrowid
            plan_id = self._insert_plan(pid, "方案 1", "abstract")
            self._conn.execute("UPDATE paper SET current_plan_id=? WHERE id=?", (plan_id, pid))
            return pid

    def _set_state(self, key: str, value: str) -> None:
        with self._conn:
            self._conn.execute("INSERT OR REPLACE INTO app_state(key, value) VALUES (?,?)", (key, value))

    def papers(self) -> List[dict]:
        with self.lock:
            return [dict(r) for r in self._conn.execute(
                "SELECT id, name, ddl FROM paper ORDER BY sort_order, id")]

    def _paper_row(self, paper_id: int) -> sqlite3.Row:
        row = self._conn.execute("SELECT * FROM paper WHERE id=?", (paper_id,)).fetchone()
        if row is None:
            raise NotFound("paper not found")
        return row

    def paper_state(self, paper_id: int) -> dict:
        with self.lock:
            p = self._paper_row(paper_id)
            plans = []
            for pl in self._conn.execute(
                    "SELECT * FROM plan WHERE paper_id=? ORDER BY sort_order, id", (paper_id,)):
                plans.append({
                    "id": pl["id"], "name": pl["name"], "mode": pl["mode"],
                    "items": self._items(pl["id"]),
                    "can_undo": self._conn.execute(
                        "SELECT label FROM plan_undo WHERE plan_id=?", (pl["id"],)).fetchone() is not None,
                })
            current = p["current_plan_id"]
            if plans and current not in [x["id"] for x in plans]:
                current = plans[0]["id"]
            return {
                "id": p["id"], "name": p["name"], "ddl": p["ddl"],
                "smart_filter": bool(p["smart_filter"]),
                "view": json.loads(p["view_json"]) if p["view_json"] else None,
                "current_plan_id": current,
                "plans": plans,
                "candidates": [r[0] for r in self._conn.execute(
                    "SELECT opportunity_id FROM candidate WHERE paper_id=? ORDER BY added_at",
                    (paper_id,))],
                "visibility": {r[0]: r[1] for r in self._conn.execute(
                    "SELECT opportunity_id, mode FROM visibility WHERE paper_id=?", (paper_id,))},
            }

    def update_paper(self, paper_id: int, changes: dict) -> None:
        with self.lock:
            self._paper_row(paper_id)
            sets, vals = [], []
            if "name" in changes:
                sets.append("name=?")
                vals.append(_name(changes["name"], "论文"))
            if "ddl" in changes:
                sets.append("ddl=?")
                vals.append(_ddl(changes["ddl"]))
            if "smart_filter" in changes:
                sets.append("smart_filter=?")
                vals.append(1 if changes["smart_filter"] else 0)
            if "view" in changes:
                view = changes["view"]
                if view is not None and not (isinstance(view, dict) and len(json.dumps(view)) < 2000):
                    raise ValueError("invalid view")
                sets.append("view_json=?")
                vals.append(json.dumps(view) if view is not None else None)
            if "current_plan_id" in changes:
                self._plan_row(int(changes["current_plan_id"]), paper_id)
                sets.append("current_plan_id=?")
                vals.append(int(changes["current_plan_id"]))
            if not sets:
                return
            with self._conn:
                self._conn.execute("UPDATE paper SET {} WHERE id=?".format(", ".join(sets)),
                                   vals + [paper_id])

    # ---------------------------------------------------------------- candidates & visibility
    def set_candidates(self, paper_id: int, add: List[str], remove: List[str]) -> None:
        with self.lock:
            self._paper_row(paper_id)
            at = now_iso()
            with self._conn:
                for oid in add:
                    self._conn.execute("INSERT OR IGNORE INTO candidate(paper_id, opportunity_id, added_at) "
                                       "VALUES (?,?,?)", (paper_id, str(oid), at))
                for oid in remove:
                    self._conn.execute("DELETE FROM candidate WHERE paper_id=? AND opportunity_id=?",
                                       (paper_id, str(oid)))
                    self._conn.execute("DELETE FROM visibility WHERE paper_id=? AND opportunity_id=?",
                                       (paper_id, str(oid)))

    def set_visibility(self, paper_id: int, opportunity_id: str, mode: Optional[str]) -> None:
        if mode not in (None, "show", "hide"):
            raise ValueError("invalid visibility mode")
        with self.lock:
            self._paper_row(paper_id)
            with self._conn:
                if mode is None:
                    self._conn.execute("DELETE FROM visibility WHERE paper_id=? AND opportunity_id=?",
                                       (paper_id, opportunity_id))
                else:
                    self._conn.execute("INSERT OR REPLACE INTO visibility(paper_id, opportunity_id, mode) "
                                       "VALUES (?,?,?)", (paper_id, opportunity_id, mode))

    def clear_visibility(self, paper_id: int) -> None:
        with self.lock, self._conn:
            self._conn.execute("DELETE FROM visibility WHERE paper_id=?", (paper_id,))

    # ---------------------------------------------------------------- plans
    def _plan_row(self, plan_id: int, paper_id: Optional[int] = None) -> sqlite3.Row:
        row = self._conn.execute("SELECT * FROM plan WHERE id=?", (plan_id,)).fetchone()
        if row is None or (paper_id is not None and row["paper_id"] != paper_id):
            raise NotFound("plan not found")
        return row

    def plan_paper(self, plan_id: int) -> int:
        with self.lock:
            return self._plan_row(plan_id)["paper_id"]

    def _items(self, plan_id: int) -> List[str]:
        return [r[0] for r in self._conn.execute(
            "SELECT opportunity_id FROM plan_item WHERE plan_id=? ORDER BY position", (plan_id,))]

    def _write_items(self, plan_id: int, items: List[str]) -> None:
        self._conn.execute("DELETE FROM plan_item WHERE plan_id=?", (plan_id,))
        self._conn.executemany("INSERT INTO plan_item(plan_id, position, opportunity_id) VALUES (?,?,?)",
                               [(plan_id, i, oid) for i, oid in enumerate(items)])

    def _insert_plan(self, paper_id: int, name: str, mode: str) -> int:
        cur = self._conn.execute(
            "INSERT INTO plan(paper_id, name, mode, created_at, sort_order) VALUES (?,?,?,?, "
            "(SELECT COALESCE(MAX(sort_order), 0) + 1 FROM plan WHERE paper_id=?))",
            (paper_id, name, mode, now_iso(), paper_id))
        return cur.lastrowid

    def create_plan(self, paper_id: int, name: str, copy_from: Optional[int] = None) -> int:
        with self.lock:
            self._paper_row(paper_id)
            mode, items = "abstract", []
            if copy_from is not None:
                src = self._plan_row(int(copy_from), paper_id)
                mode, items = src["mode"], self._items(src["id"])
            with self._conn:
                plan_id = self._insert_plan(paper_id, _name(name, "方案"), mode)
                self._write_items(plan_id, items)
                self._conn.execute("UPDATE paper SET current_plan_id=? WHERE id=?", (plan_id, paper_id))
            return plan_id

    def update_plan(self, plan_id: int, changes: dict) -> None:
        with self.lock:
            self._plan_row(plan_id)
            with self._conn:
                if "name" in changes:
                    self._conn.execute("UPDATE plan SET name=? WHERE id=?",
                                       (_name(changes["name"], "方案"), plan_id))
                if "mode" in changes:
                    if changes["mode"] not in MODES:
                        raise ValueError("invalid mode")
                    self._conn.execute("UPDATE plan SET mode=? WHERE id=?", (changes["mode"], plan_id))

    def delete_plan(self, plan_id: int) -> None:
        with self.lock:
            row = self._plan_row(plan_id)
            paper_id = row["paper_id"]
            with self._conn:
                self._conn.execute("DELETE FROM plan_item WHERE plan_id=?", (plan_id,))
                self._conn.execute("DELETE FROM plan_undo WHERE plan_id=?", (plan_id,))
                self._conn.execute("DELETE FROM plan WHERE id=?", (plan_id,))
                rest = self._conn.execute("SELECT id FROM plan WHERE paper_id=? ORDER BY sort_order, id",
                                          (paper_id,)).fetchall()
                if not rest:  # a paper always keeps at least one plan
                    new_id = self._insert_plan(paper_id, "方案 1", "abstract")
                else:
                    new_id = rest[0][0]
                cur = self._paper_row(paper_id)["current_plan_id"]
                if cur == plan_id or not rest:
                    self._conn.execute("UPDATE paper SET current_plan_id=? WHERE id=?", (new_id, paper_id))

    def edit_items(self, plan_id: int, op: str, opportunity_id: Optional[str] = None,
                   position: Optional[int] = None, target: Optional[str] = None) -> None:
        """Change only this plan's items; the previous list is kept for a single undo.

        ops: insert (opportunity_id, position), remove (opportunity_id),
             move (opportunity_id, position = new index), replace (target -> opportunity_id).
        """
        with self.lock:
            self._plan_row(plan_id)
            items = self._items(plan_id)
            before = list(items)
            if op == "insert":
                if opportunity_id in items:
                    raise ValueError("该投稿机会已在方案中")
                pos = len(items) if position is None else int(position)
                if not 0 <= pos <= len(items):
                    raise ValueError("invalid position")
                items.insert(pos, opportunity_id)
                label = "加入"
            elif op == "remove":
                if opportunity_id not in items:
                    raise ValueError("该投稿机会不在方案中")
                items.remove(opportunity_id)
                label = "移出"
            elif op == "move":
                if opportunity_id not in items:
                    raise ValueError("该投稿机会不在方案中")
                pos = int(position)
                if not 0 <= pos < len(items):
                    raise ValueError("invalid position")
                items.remove(opportunity_id)
                items.insert(pos, opportunity_id)
                label = "调整顺序"
            elif op == "replace":
                if target not in items:
                    raise ValueError("被替换的投稿机会不在方案中")
                if opportunity_id in items:
                    raise ValueError("该投稿机会已在方案中")
                items[items.index(target)] = opportunity_id
                label = "替换"
            else:
                raise ValueError("unknown op")
            if items == before:
                return
            with self._conn:
                self._conn.execute("INSERT OR REPLACE INTO plan_undo(plan_id, items_json, label, at) "
                                   "VALUES (?,?,?,?)", (plan_id, json.dumps(before), label, now_iso()))
                self._write_items(plan_id, items)

    def undo(self, plan_id: int) -> bool:
        with self.lock:
            self._plan_row(plan_id)
            row = self._conn.execute("SELECT items_json FROM plan_undo WHERE plan_id=?", (plan_id,)).fetchone()
            if row is None:
                return False
            with self._conn:
                self._write_items(plan_id, json.loads(row[0]))
                self._conn.execute("DELETE FROM plan_undo WHERE plan_id=?", (plan_id,))
            return True

    # ---------------------------------------------------------------- M3: papers & references
    def set_current(self, paper_id: int) -> None:
        with self.lock:
            self._paper_row(paper_id)
            self._set_state("current_paper", str(paper_id))

    def delete_paper(self, paper_id: int, default_ddl: str) -> int:
        """Delete a paper with its plans; return the paper that becomes current."""
        with self.lock:
            self._paper_row(paper_id)
            with self._conn:
                plan_ids = [r[0] for r in self._conn.execute("SELECT id FROM plan WHERE paper_id=?", (paper_id,))]
                for pid in plan_ids:
                    self._conn.execute("DELETE FROM plan_item WHERE plan_id=?", (pid,))
                    self._conn.execute("DELETE FROM plan_undo WHERE plan_id=?", (pid,))
                self._conn.execute("DELETE FROM plan WHERE paper_id=?", (paper_id,))
                self._conn.execute("DELETE FROM candidate WHERE paper_id=?", (paper_id,))
                self._conn.execute("DELETE FROM visibility WHERE paper_id=?", (paper_id,))
                self._conn.execute("DELETE FROM paper WHERE id=?", (paper_id,))
                self._conn.execute("DELETE FROM app_state WHERE key='current_paper'")
            return self.ensure_paper(default_ddl)

    def references(self, opportunity_id: str) -> List[dict]:
        """Papers and plans that use an opportunity (shown before a manual date edit)."""
        with self.lock:
            out = []
            for p in self._conn.execute("SELECT id, name FROM paper ORDER BY sort_order, id"):
                plans = [r[0] for r in self._conn.execute(
                    """SELECT DISTINCT pl.name FROM plan pl JOIN plan_item i ON i.plan_id = pl.id
                       WHERE pl.paper_id=? AND i.opportunity_id=? ORDER BY pl.sort_order, pl.id""",
                    (p["id"], opportunity_id))]
                cand = self._conn.execute("SELECT 1 FROM candidate WHERE paper_id=? AND opportunity_id=?",
                                          (p["id"], opportunity_id)).fetchone() is not None
                if plans or cand:
                    out.append({"paper_id": p["id"], "paper": p["name"], "plans": plans, "candidate": cand})
            return out

    def referenced_ids(self, paper_id: int) -> List[str]:
        with self.lock:
            ids = set(r[0] for r in self._conn.execute(
                "SELECT i.opportunity_id FROM plan_item i JOIN plan pl ON pl.id = i.plan_id WHERE pl.paper_id=?",
                (paper_id,)))
            ids.update(r[0] for r in self._conn.execute(
                "SELECT opportunity_id FROM candidate WHERE paper_id=?", (paper_id,)))
            ids.update(r[0] for r in self._conn.execute(
                "SELECT opportunity_id FROM visibility WHERE paper_id=?", (paper_id,)))
            return sorted(ids)

    def migrate(self, paper_id: int, mapping: Dict[str, str]) -> List[str]:
        """Point a paper's plans and selections from replaced opportunities to their
        replacements (a predicted edition replaced by the listed one). Returns the
        plan names that changed."""
        if not mapping:
            return []
        changed = []
        with self.lock, self._conn:
            for pl in self._conn.execute("SELECT id, name FROM plan WHERE paper_id=?", (paper_id,)).fetchall():
                items = self._items(pl["id"])
                new_items = []
                for oid in items:
                    nid = mapping.get(oid, oid)
                    if nid not in new_items:
                        new_items.append(nid)
                if new_items != items:
                    self._write_items(pl["id"], new_items)
                    self._conn.execute("DELETE FROM plan_undo WHERE plan_id=?", (pl["id"],))
                    changed.append(pl["name"])
            for old, new in mapping.items():
                if self._conn.execute("SELECT 1 FROM candidate WHERE paper_id=? AND opportunity_id=?",
                                      (paper_id, old)).fetchone():
                    self._conn.execute("DELETE FROM candidate WHERE paper_id=? AND opportunity_id=?", (paper_id, old))
                    self._conn.execute("INSERT OR IGNORE INTO candidate(paper_id, opportunity_id, added_at) "
                                       "VALUES (?,?,?)", (paper_id, new, now_iso()))
                self._conn.execute("DELETE FROM visibility WHERE paper_id=? AND opportunity_id=?", (paper_id, old))
        return changed
