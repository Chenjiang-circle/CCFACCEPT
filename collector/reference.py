"""Import previous-edition dates crawled from official sites (a JSON file the user
provides, e.g. conference_previous_edition_dates.json in the project root).

The crawl is automatic and marked "needs review", so it never becomes a published
value. It only supplies reference dates for past editions, which the estimator
(collector/estimate.py) uses to fill unknown dates of later editions, labelled as
estimates.

Pairing is conservative. A crawled date is attached to a CCFDDL round of the same
edition only when it fits that round's full-paper deadline:
  notification  14-270 days after the full deadline
  abstract      1-45 days before the full deadline
Entries for workshops, posters, early/phase-1 notifications, camera-ready etc. are
skipped; when several notifications fit, ones labelled "final" win, then the earliest.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .store import PROJECT_ROOT
from .timeutil import from_iso, now_iso, to_iso, tz_offset

DEFAULT_FILE = PROJECT_ROOT / "conference_previous_edition_dates.json"
SOURCE = "official-crawl"

NOTIFY_RANGE = (14, 270)
ABSTRACT_RANGE = (1, 45)

_SKIP_COMMON = ("workshop", "tutorial", "poster", "demo", "doctoral", "phd", "student", "industr",
                "artifact", "competition", "challenge", "late-breaking", "late breaking", "camera",
                "journal", "short paper", "position paper", "findings", "satellite")
_SKIP_NOTIFY = _SKIP_COMMON + ("early", "phase 1", "phase-1", "first round", "first-round", "desk",
                               "rebuttal", "revision", "shepherd", "conditional", "registration",
                               "intent", "reject only")

SCHEMA = """CREATE TABLE IF NOT EXISTS ref_date (
    opportunity_id TEXT NOT NULL, kind TEXT NOT NULL, value_utc TEXT NOT NULL,
    label TEXT, evidence TEXT, source_url TEXT, source TEXT, imported_at TEXT,
    PRIMARY KEY (opportunity_id, kind))"""


def file_sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(str(path), "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _candidates(entries, skip) -> List[dict]:
    out = []
    for e in entries or []:
        text = " ".join(str(e.get(k) or "") for k in ("label", "evidence", "section")).lower()
        if any(word in text for word in skip):
            continue
        for v in e.get("date_values") or []:
            if not v.get("year_explicit"):
                continue
            iso = v.get("date_iso") or (v.get("range_end_date") if v.get("is_range") else None)
            if not iso:
                continue
            try:
                day = date.fromisoformat(iso)
            except ValueError:
                continue
            out.append({"day": day, "label": e.get("label") or "", "evidence": (e.get("evidence") or "")[:300],
                        "url": e.get("source_url"), "final": "final" in (e.get("label") or "").lower(),
                        "range": bool(v.get("is_range"))})
    return out


def _end_of_day(day: date, tz_name: Optional[str]) -> str:
    """23:59:59 of that day in the edition's timezone (AoE when unknown)."""
    local = datetime(day.year, day.month, day.day, 23, 59, 59)
    off = tz_offset(tz_name, local)
    if off is None:
        off = timedelta(hours=-12)
    return to_iso(local.replace(tzinfo=timezone(off)))


def _pick(cands: List[dict], full_iso: str, lo: int, hi: int, after: bool) -> Optional[dict]:
    full_day = from_iso(full_iso).date()
    fit = []
    for c in cands:
        gap = (c["day"] - full_day).days if after else (full_day - c["day"]).days
        if lo <= gap <= hi:
            fit.append((gap, c))
    if not fit:
        return None
    if after and any(c["final"] for _, c in fit):
        fit = [(g, c) for g, c in fit if c["final"]]
    fit.sort(key=lambda gc: gc[0] if after else -gc[0])  # earliest notification / earliest abstract
    return fit[0][1]


def pair(conn, data: dict) -> Tuple[List[tuple], Counter]:
    """Match crawled dates to CCFDDL rounds. Returns (rows for ref_date, stats)."""
    stats = Counter()
    rows = []
    for c in data.get("conferences") or []:
        key = c.get("catalog_conference_id")
        year = c.get("previous_edition_year")
        if not key or not year:
            stats["no_previous_edition"] += 1
            continue
        rounds = conn.execute(
            """SELECT o.id, o.timezone, d.source_utc AS full_utc, d.source_status AS fs,
                      a.source_status AS abs_status
               FROM opportunity o
               JOIN date_field d ON d.opportunity_id = o.id AND d.kind = 'full'
               LEFT JOIN date_field a ON a.opportunity_id = o.id AND a.kind = 'abstract'
               WHERE o.conference_key = ? AND o.year = ? AND o.source = 'ccfddl'
               ORDER BY o.round_index""", (key, int(year))).fetchall()
        if not rounds:
            stats["edition_not_in_library"] += 1
            continue
        dates = c.get("dates") or {}
        notes = _candidates(dates.get("acceptance_notification"), _SKIP_NOTIFY)
        abstracts = _candidates(dates.get("abstract_deadline"), _SKIP_COMMON)
        got_any = False
        for r in rounds:
            if r["fs"] != "published" or not r["full_utc"]:
                stats["round_without_full_deadline"] += 1
                continue
            n = _pick(notes, r["full_utc"], NOTIFY_RANGE[0], NOTIFY_RANGE[1], after=True)
            if n:
                rows.append((r["id"], "notification", _end_of_day(n["day"], r["timezone"]), n["label"],
                             n["evidence"], n["url"]))
                stats["notification_paired"] += 1
                got_any = True
            # Abstracts only matter where CCFDDL lists none for that round.
            if r["abs_status"] == "missing":
                a = _pick(abstracts, r["full_utc"], ABSTRACT_RANGE[0], ABSTRACT_RANGE[1], after=False)
                if a:
                    rows.append((r["id"], "abstract", _end_of_day(a["day"], r["timezone"]), a["label"],
                                 a["evidence"], a["url"]))
                    stats["abstract_paired"] += 1
                    got_any = True
        stats["conferences_with_pairs" if got_any else "conferences_without_pairs"] += 1
    return rows, stats


def import_file(conn, path: Path = DEFAULT_FILE, force: bool = False) -> dict:
    """Load the crawl file into ref_date (replacing earlier imports). Skips when the
    file is unchanged unless force=True. Returns a small report."""
    path = Path(path)
    if not path.is_file():
        return {"status": "no_file"}
    conn.execute(SCHEMA)
    sha = file_sha(path)
    row = conn.execute("SELECT value FROM meta WHERE key='reference_sha'").fetchone()
    if row and row[0] == sha and not force:
        return {"status": "unchanged"}
    data = json.loads(path.read_text(encoding="utf-8"))
    rows, stats = pair(conn, data)
    at = now_iso()
    with conn:
        conn.execute("DELETE FROM ref_date WHERE source = ?", (SOURCE,))
        conn.executemany(
            "INSERT OR REPLACE INTO ref_date(opportunity_id, kind, value_utc, label, evidence, source_url, "
            "source, imported_at) VALUES (?,?,?,?,?,?,?,?)",
            [r + (SOURCE, at) for r in rows])
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('reference_sha', ?)", (sha,))
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('reference_file', ?)", (path.name,))
    report = dict(stats)
    report.update(status="imported", rows=len(rows), file=path.name)
    return report


def load(conn) -> Dict[str, Dict[str, dict]]:
    """{opportunity_id: {kind: {'v', 'label', 'url'}}} for the estimator."""
    conn.execute(SCHEMA)
    out: Dict[str, Dict[str, dict]] = {}
    for r in conn.execute("SELECT opportunity_id, kind, value_utc, label, source_url FROM ref_date"):
        out.setdefault(r[0], {})[r[1]] = {"v": r[2], "label": r[3], "url": r[4]}
    return out
