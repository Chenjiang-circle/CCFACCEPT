"""Local conference library (SQLite).

Kept separate from user planning data. SQL stays compatible with SQLite 3.7
(no UPSERT, no window functions) because some Python builds ship old versions.

Each date keeps three layers side by side: the collected source value, an automatic
estimate, and a manual value. Collection only ever writes the source layer.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from .timeutil import now_iso

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = PROJECT_ROOT / "data"
LIBRARY_DB = "library.db"
SCHEMA_VERSION = "2"

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)""",
    """CREATE TABLE IF NOT EXISTS field (
        sub TEXT PRIMARY KEY, name TEXT, name_en TEXT)""",
    """CREATE TABLE IF NOT EXISTS conference (
        key TEXT PRIMARY KEY, title TEXT NOT NULL, full_name TEXT, sub TEXT,
        ccf_rank TEXT, core_rank TEXT, thcpl_rank TEXT, dblp TEXT, source_path TEXT,
        collected_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS opportunity (
        id TEXT PRIMARY KEY, conference_key TEXT NOT NULL, year INTEGER,
        edition_id TEXT, round_index INTEGER, round_label TEXT, link TEXT,
        timezone TEXT, date_text TEXT, place TEXT,
        is_predicted INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1,
        source TEXT, collected_at TEXT)""",
    """CREATE INDEX IF NOT EXISTS opportunity_conf ON opportunity(conference_key)""",
    """CREATE TABLE IF NOT EXISTS date_field (
        opportunity_id TEXT NOT NULL, kind TEXT NOT NULL,
        raw TEXT, tz TEXT, source_utc TEXT, source_status TEXT, precision TEXT,
        est_utc TEXT, est_method TEXT, est_ref TEXT,
        manual_utc TEXT, manual_precision TEXT, manual_at TEXT,
        PRIMARY KEY (opportunity_id, kind))""",
    """CREATE TABLE IF NOT EXISTS accept_rate (
        id INTEGER PRIMARY KEY AUTOINCREMENT, conference_key TEXT NOT NULL,
        source TEXT NOT NULL, external_key TEXT, track TEXT, year INTEGER,
        submitted INTEGER, accepted INTEGER, rate REAL, label TEXT, url TEXT)""",
    """CREATE INDEX IF NOT EXISTS accept_rate_conf ON accept_rate(conference_key)""",
    """CREATE TABLE IF NOT EXISTS source_state (
        source TEXT PRIMARY KEY, last_attempt TEXT, last_success TEXT,
        last_error TEXT, version TEXT, item_count INTEGER, note TEXT)""",
    """CREATE TABLE IF NOT EXISTS change_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, opportunity_id TEXT, kind TEXT,
        old_utc TEXT, new_utc TEXT, old_status TEXT, new_status TEXT)""",
    """CREATE TABLE IF NOT EXISTS match_log (
        source TEXT, external_key TEXT, conference_key TEXT, how TEXT, logged_at TEXT,
        PRIMARY KEY (source, external_key))""",
    """CREATE TABLE IF NOT EXISTS issue_log (source TEXT, message TEXT, logged_at TEXT)""",
    # dates crawled from official sites (reference only, see collector/reference.py)
    """CREATE TABLE IF NOT EXISTS ref_date (
        opportunity_id TEXT NOT NULL, kind TEXT NOT NULL, value_utc TEXT NOT NULL,
        label TEXT, evidence TEXT, source_url TEXT, source TEXT, imported_at TEXT,
        PRIMARY KEY (opportunity_id, kind))""",
]


def connect(data_dir: Path = DEFAULT_DATA_DIR, init: bool = True) -> sqlite3.Connection:
    """Open the library. Pass init=False for read-only request handlers so they never
    take a write lock (the schema is created once at startup)."""
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(data_dir / LIBRARY_DB), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    if init:
        init_schema(conn)
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    with conn:
        for stmt in SCHEMA:
            conn.execute(stmt)
        # v2: predicted editions can point at the listed edition that replaced them.
        cols = {r[1] for r in conn.execute("PRAGMA table_info(opportunity)")}
        if "replaced_by" not in cols:
            conn.execute("ALTER TABLE opportunity ADD COLUMN replaced_by TEXT")
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
                     (SCHEMA_VERSION,))


# ---------------------------------------------------------------- source state

def get_state(conn: sqlite3.Connection, source: str) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM source_state WHERE source=?", (source,)).fetchone()


def _set_state(conn, source, **fields) -> None:
    row = get_state(conn, source)
    if row is None:
        conn.execute("INSERT INTO source_state(source) VALUES (?)", (source,))
    cols = ", ".join("{}=?".format(k) for k in fields)
    conn.execute("UPDATE source_state SET {} WHERE source=?".format(cols),
                 list(fields.values()) + [source])


def mark_attempt(conn, source: str) -> None:
    with conn:
        _set_state(conn, source, last_attempt=now_iso())


def mark_failure(conn, source: str, error: str) -> None:
    with conn:
        _set_state(conn, source, last_error=error[:2000])


def mark_unchanged(conn, source: str, note: str) -> None:
    with conn:
        _set_state(conn, source, last_success=now_iso(), last_error=None, note=note)


# ---------------------------------------------------------------- CCFDDL

def write_ccfddl(conn: sqlite3.Connection, types: List[dict], conferences: List[dict],
                 opportunities: List[dict], rates: List[dict], issues: List[str],
                 version: str) -> dict:
    """Replace CCFDDL-derived data in one transaction; manual values are preserved."""
    at = now_iso()
    existing: Dict[Tuple[str, str], Tuple[Optional[str], Optional[str]]] = {
        (r["opportunity_id"], r["kind"]): (r["source_utc"], r["source_status"])
        for r in conn.execute("SELECT opportunity_id, kind, source_utc, source_status FROM date_field")
    }
    changes = 0
    with conn:
        conn.execute("DELETE FROM field")
        conn.executemany("INSERT INTO field(sub, name, name_en) VALUES (?,?,?)",
                         [(t["sub"], t["name"], t["name_en"]) for t in types])

        conn.executemany(
            """INSERT OR REPLACE INTO conference(key, title, full_name, sub, ccf_rank, core_rank,
               thcpl_rank, dblp, source_path, collected_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            [(c["key"], c["title"], c["full_name"], c["sub"], c["ccf_rank"], c["core_rank"],
              c["thcpl_rank"], c["dblp"], c["source_path"], at) for c in conferences])

        # Opportunities that vanished from the source stay in the library (plans may
        # reference them) but are flagged inactive.
        conn.execute("UPDATE opportunity SET active=0 WHERE source='ccfddl'")
        conn.executemany(
            """INSERT OR REPLACE INTO opportunity(id, conference_key, year, edition_id, round_index,
               round_label, link, timezone, date_text, place, is_predicted, active, source,
               collected_at) VALUES (?,?,?,?,?,?,?,?,?,?,0,1,'ccfddl',?)""",
            [(o["id"], o["conference_key"], o["year"], o["edition_id"], o["round_index"],
              o["round_label"], o["link"], o["timezone"], o["date_text"], o["place"], at)
             for o in opportunities])

        for o in opportunities:
            for kind, d in o["dates"].items():
                k = (o["id"], kind)
                if k in existing:
                    old_utc, old_status = existing[k]
                    if old_utc != d["value_utc"] or old_status != d["status"]:
                        changes += 1
                        conn.execute(
                            """INSERT INTO change_log(at, opportunity_id, kind, old_utc, new_utc,
                               old_status, new_status) VALUES (?,?,?,?,?,?,?)""",
                            (at, o["id"], kind, old_utc, d["value_utc"], old_status, d["status"]))
                    conn.execute(
                        """UPDATE date_field SET raw=?, tz=?, source_utc=?, source_status=?,
                           precision=? WHERE opportunity_id=? AND kind=?""",
                        (d["raw"], o["timezone"], d["value_utc"], d["status"], d["precision"],
                         o["id"], kind))
                else:
                    conn.execute(
                        """INSERT INTO date_field(opportunity_id, kind, raw, tz, source_utc,
                           source_status, precision) VALUES (?,?,?,?,?,?,?)""",
                        (o["id"], kind, d["raw"], o["timezone"], d["value_utc"], d["status"],
                         d["precision"]))

        conn.execute("DELETE FROM accept_rate WHERE source='ccfddl'")
        _insert_rates(conn, rates, external_key=None)

        conn.execute("DELETE FROM issue_log WHERE source='ccfddl'")
        conn.executemany("INSERT INTO issue_log(source, message, logged_at) VALUES ('ccfddl',?,?)",
                         [(m, at) for m in issues])
        _set_state(conn, "ccfddl", last_success=at, last_error=None, version=version,
                   item_count=len(opportunities),
                   note="{} conferences, {} opportunities, {} date changes".format(
                       len(conferences), len(opportunities), changes))
    return {"conferences": len(conferences), "opportunities": len(opportunities),
            "rates": len(rates), "issues": len(issues), "changes": changes}


def _insert_rates(conn, rates: Iterable[dict], external_key: Optional[str]) -> None:
    conn.executemany(
        """INSERT INTO accept_rate(conference_key, source, external_key, track, year, submitted,
           accepted, rate, label, url) VALUES (?,?,?,?,?,?,?,?,?,?)""",
        [(r["conference_key"], r["source"], external_key, r.get("track"), r.get("year"),
          r.get("submitted"), r.get("accepted"), r.get("rate"), r.get("label"), r.get("url"))
         for r in rates])


def conference_index(conn: sqlite3.Connection) -> List[dict]:
    return [dict(r) for r in conn.execute("SELECT key, title, dblp FROM conference")]


# ---------------------------------------------------------------- OpenAccept

def write_openaccept_page(conn: sqlite3.Connection, slug: str, conference_key: Optional[str],
                          how: str, rows: List[dict]) -> None:
    """Replace stats for one OpenAccept page; unmatched pages only update the match log."""
    at = now_iso()
    with conn:
        conn.execute("INSERT OR REPLACE INTO match_log(source, external_key, conference_key, how, "
                     "logged_at) VALUES ('openaccept',?,?,?,?)", (slug, conference_key, how, at))
        conn.execute("DELETE FROM accept_rate WHERE source='openaccept' AND external_key=?", (slug,))
        if conference_key:
            _insert_rates(conn, rows, external_key=slug)


def finish_openaccept(conn: sqlite3.Connection, pages: int, matched: int, failed: List[str]) -> None:
    at = now_iso()
    with conn:
        conn.execute("DELETE FROM issue_log WHERE source='openaccept'")
        conn.executemany(
            "INSERT INTO issue_log(source, message, logged_at) VALUES ('openaccept',?,?)",
            [(m, at) for m in failed])
        note = "{} pages, {} matched, {} failed".format(pages, matched, len(failed))
        if failed and len(failed) >= pages:
            _set_state(conn, "openaccept", last_error="all pages failed", note=note)
        else:
            _set_state(conn, "openaccept", last_success=at,
                       last_error=("{} pages failed".format(len(failed)) if failed else None),
                       item_count=matched, note=note)


# ---------------------------------------------------------------- manual values

def set_manual(conn: sqlite3.Connection, opportunity_id: str, kind: str, value_utc: Optional[str],
               precision: Optional[str]) -> None:
    """Set (or clear, with value_utc=None) the manual layer of one date."""
    at = now_iso()
    with conn:
        cur = conn.execute(
            "UPDATE date_field SET manual_utc=?, manual_precision=?, manual_at=? WHERE opportunity_id=? AND kind=?",
            (value_utc, precision if value_utc else None, at if value_utc else None, opportunity_id, kind))
        if cur.rowcount == 0:
            if value_utc is None:
                return
            conn.execute("INSERT INTO date_field(opportunity_id, kind, source_status, manual_utc, "
                         "manual_precision, manual_at) VALUES (?,?,'missing',?,?,?)",
                         (opportunity_id, kind, value_utc, precision, at))


def recent_changes(conn: sqlite3.Connection, limit: int = 200) -> dict:
    """Date changes recorded by the most recent refresh that changed anything."""
    row = conn.execute("SELECT MAX(at) FROM change_log").fetchone()
    if not row or not row[0]:
        return {"at": None, "items": []}
    items = [dict(r) for r in conn.execute(
        """SELECT l.opportunity_id, l.kind, l.old_utc, l.new_utc, l.old_status, l.new_status,
                  c.title, o.year, o.round_label
           FROM change_log l LEFT JOIN opportunity o ON o.id = l.opportunity_id
           LEFT JOIN conference c ON c.key = o.conference_key
           WHERE l.at = ? ORDER BY c.title, o.year LIMIT ?""", (row[0], limit))]
    return {"at": row[0], "items": items}
