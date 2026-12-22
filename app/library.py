"""Read-side queries over the conference library, including effective-date rules.

Effective value priority: manual > published source value > automatic estimate > unknown.
The manual flag is reported separately so the UI can show it next to the underlying
published/estimated status.
"""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from typing import Dict, List, Optional

from collector import ccfddl as ccfddl_src

from . import review

KINDS = ("abstract", "full", "rebuttal", "notification")


def ccf_rank(value):
    """CCFDDL marks non-CCF venues as 'N'; expose only A/B/C, otherwise None."""
    return value if value in ("A", "B", "C") else None


def other_rank(value):
    """CORE / Tsinghua ranks: 'N' means not ranked."""
    return None if value in (None, "", "N") else value


def effective(row) -> dict:
    """Compact effective date: v=value(UTC ISO), p=precision, s=status, m=manual, r=reason.

    Status values: published, estimated, unknown, and 'none' for an abstract deadline
    the source does not list. CCFDDL only lists abstract deadlines that exist, so an
    absent one is treated as "no separate abstract deadline" (reason
    'assumed_no_abstract'); callers then use the full-paper deadline in its place.
    A TBD or unparseable abstract stays unknown, and a manual value still wins.
    """
    if row is None:
        return {"v": None, "p": None, "s": "unknown", "m": False, "r": "missing"}
    src_ok = row["source_status"] == "published" and row["source_utc"]
    reason = None
    if src_ok:
        base_v, base_s, base_p = row["source_utc"], "published", row["precision"]
    elif row["est_utc"]:
        base_v, base_s, base_p = row["est_utc"], "estimated", "date"
    elif row["kind"] == "abstract" and (row["source_status"] or "missing") == "missing":
        base_v, base_s, base_p = None, "none", None
        reason = "assumed_no_abstract"
    else:
        base_v, base_s, base_p = None, "unknown", None
    if base_v is None and reason is None:
        reason = row["source_status"] or "missing"
    if row["manual_utc"]:
        return {"v": row["manual_utc"], "p": row["manual_precision"] or "datetime",
                "s": base_s, "m": True, "r": reason}
    return {"v": base_v, "p": base_p, "s": base_s, "m": False, "r": reason}


def _dates_by_opp(conn, where: str = "", params=()) -> Dict[str, Dict[str, sqlite3.Row]]:
    out: Dict[str, Dict[str, sqlite3.Row]] = defaultdict(dict)
    for r in conn.execute("SELECT * FROM date_field " + where, params):
        out[r["opportunity_id"]][r["kind"]] = r
    return out


def _headline_rates(conn) -> Dict[str, dict]:
    """Latest-year rate per conference: CCFDDL first, OpenAccept (main track) as fallback."""
    best: Dict[str, dict] = {}
    rows = conn.execute(
        "SELECT conference_key, source, track, year, rate, label FROM accept_rate "
        "WHERE rate IS NOT NULL AND year IS NOT NULL").fetchall()

    def rank(r):
        src = 0 if r["source"] == "ccfddl" else 1
        main = 0 if (r["track"] is None or "main" in (r["track"] or "").lower()) else 1
        return (src, main, -r["year"])

    for r in rows:
        cur = best.get(r["conference_key"])
        if cur is None or rank(r) < cur["_rank"]:
            best[r["conference_key"]] = {"rate": r["rate"], "year": r["year"],
                                         "source": r["source"], "track": r["track"],
                                         "_rank": rank(r)}
    for v in best.values():
        v.pop("_rank")
    return best


def list_opportunities(conn) -> List[dict]:
    dates = _dates_by_opp(conn)
    rates = _headline_rates(conn)
    out = []
    for r in conn.execute(
            """SELECT o.*, c.title, c.full_name, c.sub, c.ccf_rank, c.core_rank
               FROM opportunity o JOIN conference c ON c.key = o.conference_key
               ORDER BY o.conference_key, o.year, o.round_index"""):
        d = dates.get(r["id"], {})
        out.append({
            "id": r["id"],
            "conf": r["conference_key"],
            "title": r["title"],
            "full_name": r["full_name"],
            "sub": r["sub"],
            "ccf": ccf_rank(r["ccf_rank"]),
            "core": other_rank(r["core_rank"]),
            "year": r["year"],
            "round": r["round_index"],
            "round_label": r["round_label"],
            "predicted": bool(r["is_predicted"]),
            "active": bool(r["active"]),
            "dates": {k: effective(d.get(k)) for k in KINDS},
            "rate": rates.get(r["conference_key"]),
            "review": review.brief(r["conference_key"]),
        })
    return out


def opportunity_detail(conn, opp_id: str) -> Optional[dict]:
    r = conn.execute(
        """SELECT o.*, c.title, c.full_name, c.sub, c.ccf_rank, c.core_rank, c.thcpl_rank,
                  c.dblp, c.source_path, f.name AS field_name
           FROM opportunity o JOIN conference c ON c.key = o.conference_key
           LEFT JOIN field f ON f.sub = c.sub WHERE o.id = ?""", (opp_id,)).fetchone()
    if r is None:
        return None
    d = _dates_by_opp(conn, "WHERE opportunity_id = ?", (opp_id,)).get(opp_id, {})
    dates = {}
    for k in KINDS:
        row = d.get(k)
        e = effective(row)
        e.update({
            "raw": row["raw"] if row else None,
            "tz": row["tz"] if row else r["timezone"],
            "source_status": row["source_status"] if row else "missing",
            "est_method": row["est_method"] if row else None,
            "est_ref": row["est_ref"] if row else None,
        })
        dates[k] = e

    rates: Dict[str, Dict[str, List[dict]]] = {"ccfddl": {}, "openaccept": {}}
    for a in conn.execute(
            "SELECT * FROM accept_rate WHERE conference_key = ? ORDER BY source, track, year DESC",
            (r["conference_key"],)):
        rates.setdefault(a["source"], {}).setdefault(a["track"] or "", []).append({
            "year": a["year"], "submitted": a["submitted"], "accepted": a["accepted"],
            "rate": a["rate"], "label": a["label"], "url": a["url"]})

    oa = conn.execute("SELECT external_key FROM match_log WHERE source='openaccept' AND "
                      "conference_key = ?", (r["conference_key"],)).fetchall()
    siblings = [dict(s) for s in conn.execute(
        """SELECT id, year, round_index, round_label, is_predicted FROM opportunity
           WHERE conference_key = ? ORDER BY year DESC, round_index""", (r["conference_key"],))]

    return {
        "id": r["id"], "conf": r["conference_key"], "title": r["title"],
        "full_name": r["full_name"], "sub": r["sub"], "field_name": r["field_name"],
        "ccf": ccf_rank(r["ccf_rank"]), "core": other_rank(r["core_rank"]), "thcpl": other_rank(r["thcpl_rank"]),
        "year": r["year"], "round": r["round_index"], "round_label": r["round_label"],
        "edition_id": r["edition_id"], "link": r["link"], "timezone": r["timezone"],
        "date_text": r["date_text"], "place": r["place"],
        "predicted": bool(r["is_predicted"]), "active": bool(r["active"]),
        "collected_at": r["collected_at"],
        "dates": dates,
        "rates": rates,
        "review": review.policy(r["conference_key"]),
        "sources": {
            "ccfddl_file": "{}/blob/main/{}".format(ccfddl_src.REPO_URL, r["source_path"])
            if r["source_path"] else None,
            "openaccept_pages": ["https://openaccept.org/c/{}/".format(x["external_key"])
                                 for x in oa],
        },
        "siblings": siblings,
    }


def fields(conn) -> List[dict]:
    return [dict(r) for r in conn.execute("SELECT sub, name, name_en FROM field ORDER BY sub")]


def source_states(conn) -> Dict[str, dict]:
    return {r["source"]: dict(r) for r in conn.execute("SELECT * FROM source_state")}


def load_infos(conn, ids) -> Dict[str, dict]:
    """Effective dates for specific opportunities (used by the timing checks)."""
    ids = list(dict.fromkeys(ids))
    out: Dict[str, dict] = {}
    for start in range(0, len(ids), 500):  # stay under SQLite's parameter limit
        chunk = ids[start:start + 500]
        marks = ",".join("?" * len(chunk))
        dates = _dates_by_opp(conn, "WHERE opportunity_id IN ({})".format(marks), chunk)
        for r in conn.execute(
                """SELECT o.id, o.year, o.round_label, c.title FROM opportunity o
                   JOIN conference c ON c.key = o.conference_key
                   WHERE o.id IN ({})""".format(marks), chunk):
            d = dates.get(r["id"], {})
            out[r["id"]] = {"id": r["id"], "title": r["title"], "year": r["year"],
                            "round_label": r["round_label"],
                            "dates": {k: effective(d.get(k)) for k in KINDS}}
    return out


def current_ids(conn, min_year: int) -> List[str]:
    """Listed or predicted opportunities recent enough that they may still be open."""
    return [r[0] for r in conn.execute(
        "SELECT id FROM opportunity WHERE active=1 AND year >= ?", (min_year,))]


def replacements(conn, ids) -> Dict[str, str]:
    """{predicted id: listed id} for given ids whose predicted edition was replaced."""
    ids = list(ids)
    out: Dict[str, str] = {}
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        for r in conn.execute("SELECT id, replaced_by FROM opportunity WHERE replaced_by IS NOT NULL AND id IN ({})"
                              .format(",".join("?" * len(chunk))), chunk):
            out[r["id"]] = r["replaced_by"]
    return out
