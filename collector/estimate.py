"""Date estimates and predicted editions (requirements 7.3 / 7.4).

Runs after every CCFDDL refresh. It only writes the estimate layer (est_* columns)
and rows with source='predicted'; collected values and manual values are never
touched.

Rules:
- References come only from the same conference and the same round. Rounds are
  matched across years by their note text, or by position when both years have
  the same number of rounds. Otherwise nothing is estimated.
- A TBD deadline is estimated by moving the reference round's date forward by
  whole years.
- A missing notification is estimated from the reference round's "full deadline ->
  notification" gap, applied to this round's full deadline.
- A conference whose latest listed edition is recent gets predicted editions for
  the following years, built from that edition's rounds; deadlines more than two
  years ahead or already passed are skipped.
- Every estimate must keep abstract <= full <= notification, otherwise it is dropped.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from . import reference
from .timeutil import from_iso, now_iso, to_iso

KINDS = ("abstract", "full", "notification")
LOOKBACK_YEARS = 3
PREDICT_YEARS = 3
HORIZON_DAYS = 730
STALE_YEARS = 2  # do not predict for conferences with no edition in the last 2 years

_MONTHS = ("january february march april may june july august september october november december "
           "jan feb mar apr jun jul aug sep sept oct nov dec").split()
_WORD_RE = re.compile(r"[a-z]+")


def norm_label(text: Optional[str]) -> str:
    """Round note without dates/numbers, e.g. 'Cycle 1; rebuttal Jan 26' -> 'cycle rebuttal'."""
    words = [w for w in _WORD_RE.findall((text or "").lower()) if w not in _MONTHS]
    return " ".join(words)


def shift_years(iso: str, years: int) -> str:
    dt = from_iso(iso)
    try:
        moved = dt.replace(year=dt.year + years)
    except ValueError:  # 29 February
        moved = dt.replace(year=dt.year + years, day=28)
    return to_iso(moved)


def _days(a: str, b: str) -> float:
    return (from_iso(b) - from_iso(a)).total_seconds() / 86400.0


class Round:
    def __init__(self, row, dates: Dict[str, dict]):
        self.id = row["id"]
        self.conf = row["conference_key"]
        self.title = row["title"]
        self.year = row["year"]
        self.index = row["round_index"]
        self.label = row["round_label"]
        self.timezone = row["timezone"]
        self.d = dates  # kind -> {'v': source value or None, 'status': source status}
        self.ref: Dict[str, dict] = {}  # crawled official-site dates (reference only)

    def pub(self, kind: str) -> Optional[str]:
        x = self.d.get(kind)
        return x["v"] if x and x["status"] == "published" and x["v"] else None

    def hist(self, kind: str) -> Optional[str]:
        """Value usable as a historical reference: CCFDDL first, then the crawl."""
        return self.pub(kind) or (self.ref[kind]["v"] if kind in self.ref else None)

    def from_crawl(self, kind: str) -> bool:
        return not self.pub(kind) and kind in self.ref

    def status(self, kind: str) -> str:
        x = self.d.get(kind)
        return x["status"] if x else "missing"

    def name(self) -> str:
        return "{} {}".format(self.title, self.year)


def match_round(rounds_in_target_year: int, index: int, label: Optional[str],
                ref_rounds: List[Round]) -> Optional[Round]:
    key = norm_label(label)
    if key:
        same = [r for r in ref_rounds if norm_label(r.label) == key]
        if len(same) == 1:
            return same[0]
    if len(ref_rounds) == rounds_in_target_year and index < len(ref_rounds):
        return ref_rounds[index]
    return None


def _load(conn):
    dates: Dict[str, Dict[str, dict]] = defaultdict(dict)
    for r in conn.execute("SELECT opportunity_id, kind, source_utc, source_status FROM date_field"):
        dates[r["opportunity_id"]][r["kind"]] = {"v": r["source_utc"], "status": r["source_status"]}
    confs: Dict[str, Dict[int, List[Round]]] = defaultdict(lambda: defaultdict(list))
    for row in conn.execute(
            """SELECT o.id, o.conference_key, o.year, o.round_index, o.round_label, o.timezone,
                      c.title FROM opportunity o JOIN conference c ON c.key = o.conference_key
               WHERE o.source = 'ccfddl' AND o.active = 1
               ORDER BY o.conference_key, o.year, o.round_index"""):
        confs[row["conference_key"]][row["year"]].append(Round(row, dates.get(row["id"], {})))
    refs = reference.load(conn)
    for years in confs.values():
        for rounds in years.values():
            for r in rounds:
                r.ref = refs.get(r.id, {})
    return confs


def _find_ref(years: Dict[int, List[Round]], year: int, n_rounds: int, index: int,
              label: Optional[str], need) -> Optional[Round]:
    for y in range(year - 1, year - 1 - LOOKBACK_YEARS, -1):
        if y not in years:
            continue
        ref = match_round(n_rounds, index, label, years[y])
        if ref is not None and need(ref):
            return ref
    return None


def _shift_est(ref: Round, kind: str, years: int) -> dict:
    return {"v": shift_years(ref.pub(kind), years),
            "method": "按 {} 届同轮次日期平移 {} 年".format(ref.year, years), "ref": ref.name()}


CRAWL_NOTE = "往届官网日期（自动抓取，待核验）"


def _gap_est(ref: Round, full_value: str) -> dict:
    gap = round(_days(ref.pub("full"), ref.hist("notification")))
    value = to_iso(from_iso(full_value) + timedelta(days=gap))
    if ref.from_crawl("notification"):
        return {"v": value, "ref": ref.ref["notification"].get("url") or ref.name(),
                "method": "按往届估算：{} 届官网结果通知（自动抓取，待核验）距全文截止约 {} 天".format(ref.year, gap)}
    return {"v": value, "method": "按 {} 届“全文截止→结果通知”间隔约 {} 天推算".format(ref.year, gap),
            "ref": ref.name()}


def _abstract_gap_est(ref: Round, full_value: str) -> dict:
    """Abstract deadline from a crawled earlier edition: same lead time before the full deadline."""
    lead = round(_days(ref.ref["abstract"]["v"], ref.pub("full")))
    value = to_iso(from_iso(full_value) - timedelta(days=lead))
    return {"v": value, "ref": ref.ref["abstract"].get("url") or ref.name(),
            "method": "按往届估算：{} 届官网摘要截止（自动抓取，待核验）早于全文截止约 {} 天".format(ref.year, lead)}


def _crawl_own(r: Round, kind: str) -> dict:
    x = r.ref[kind]
    return {"v": x["v"], "ref": x.get("url") or r.name(),
            "method": "{}：{}".format(CRAWL_NOTE, x.get("label") or kind)}


def _predicted_label(base: Round, rounds: int) -> Optional[str]:
    """Base-round notes often carry that year's dates ("Submissions open Jan 08 2026");
    copying them onto a predicted edition would show stale dates, so keep only
    notes without numbers."""
    if base.label and not re.search(r"\d", base.label):
        return base.label
    return "第 {} 轮".format(base.index + 1) if rounds > 1 else None


def _check_order(values: Dict[str, Optional[str]], est: Dict[str, dict]) -> Dict[str, dict]:
    """Drop estimates that would break abstract <= full <= notification."""
    def val(k):
        return est[k]["v"] if k in est else values.get(k)
    if "notification" in est and val("full") and val("notification") < val("full"):
        est.pop("notification")
    if "abstract" in est and val("full") and val("abstract") > val("full"):
        est.pop("abstract")
    if "full" in est:
        if val("abstract") and val("abstract") > est["full"]["v"]:
            est.pop("full")
        elif val("notification") and val("notification") < est["full"]["v"]:
            est.pop("full")
    return est


def compute(conn, now: Optional[str] = None):
    """Return (estimates for listed rounds, predicted rounds)."""
    now = now or now_iso()
    now_dt = from_iso(now)
    confs = _load(conn)
    estimates: Dict[Tuple[str, str], Optional[dict]] = {}
    predicted: Dict[str, dict] = {}

    for conf, years in confs.items():
        # 1) Fill gaps in listed editions.
        for year, rounds in years.items():
            for r in rounds:
                need_full = r.status("full") in ("tbd", "invalid")
                est: Dict[str, dict] = {}
                if need_full:
                    ref = _find_ref(years, year, len(rounds), r.index, r.label, lambda x: x.pub("full"))
                    if ref:
                        est["full"] = _shift_est(ref, "full", year - ref.year)
                full_value = r.pub("full") or (est["full"]["v"] if "full" in est else None)
                if r.status("abstract") in ("tbd", "invalid"):
                    ref = _find_ref(years, year, len(rounds), r.index, r.label, lambda x: x.pub("abstract"))
                    if ref:
                        est["abstract"] = _shift_est(ref, "abstract", year - ref.year)
                elif r.status("abstract") == "missing":
                    # CCFDDL lists no abstract deadline; an official page of this or an
                    # earlier edition shows one -> estimate instead of "no abstract".
                    if "abstract" in r.ref:
                        est["abstract"] = _crawl_own(r, "abstract")
                    elif full_value:
                        ref = _find_ref(years, year, len(rounds), r.index, r.label,
                                        lambda x: x.pub("full") and x.from_crawl("abstract"))
                        if ref:
                            est["abstract"] = _abstract_gap_est(ref, full_value)
                if not r.pub("notification"):
                    if "notification" in r.ref:
                        est["notification"] = _crawl_own(r, "notification")
                    else:
                        ref = _find_ref(years, year, len(rounds), r.index, r.label,
                                        lambda x: x.pub("full") and x.hist("notification"))
                        if ref and full_value:
                            est["notification"] = _gap_est(ref, full_value)
                est = _check_order({k: r.pub(k) for k in KINDS}, est)
                for k in KINDS:
                    estimates[(r.id, k)] = est.get(k)

        # 2) Predict editions that are not listed yet.
        latest = max(years)
        if latest < now_dt.year - STALE_YEARS:
            continue
        base = years[latest]
        for step in range(1, PREDICT_YEARS + 1):
            year = latest + step
            if year in years:
                continue
            for b in base:
                if not b.pub("full"):
                    continue
                full = shift_years(b.pub("full"), step)
                full_dt = from_iso(full)
                if full_dt < now_dt - timedelta(days=30) or full_dt > now_dt + timedelta(days=HORIZON_DAYS):
                    continue
                method = "预测届次：按 {} 届同轮次日期平移 {} 年".format(latest, step)
                dates = {"full": {"v": full, "method": method, "ref": b.name()}}
                abstract_status = b.status("abstract")
                if b.pub("abstract"):
                    dates["abstract"] = {"v": shift_years(b.pub("abstract"), step), "method": method, "ref": b.name()}
                elif abstract_status == "missing":
                    ref = _find_ref(years, latest + 1, len(base), b.index, b.label,
                                    lambda x: x.pub("full") and x.from_crawl("abstract"))
                    if ref:
                        dates["abstract"] = _abstract_gap_est(ref, full)
                if b.pub("notification"):
                    dates["notification"] = {"v": shift_years(b.pub("notification"), step), "method": method,
                                             "ref": b.name()}
                else:
                    ref = _find_ref(years, latest + 1, len(base), b.index, b.label,
                                    lambda x: x.pub("full") and x.hist("notification"))
                    if ref:
                        dates["notification"] = _gap_est(ref, full)
                dates = _check_order({}, dates)
                if "full" not in dates:
                    continue
                pid = "{}/{}#{}".format(conf, year, b.index)
                predicted[pid] = {
                    "id": pid, "conference_key": conf, "year": year, "round_index": b.index,
                    "round_label": _predicted_label(b, len(base)), "timezone": b.timezone, "dates": dates,
                    # an absent abstract in the base edition means "no separate abstract"
                    "abstract_status": "missing" if abstract_status == "missing" else "tbd",
                }
    return estimates, predicted


def apply(conn, now: Optional[str] = None) -> dict:
    """Compute and store estimates and predicted editions in one transaction."""
    now = now or now_iso()
    estimates, predicted = compute(conn, now)
    current = {(r["opportunity_id"], r["kind"]): (r["est_utc"], r["est_method"], r["est_ref"])
               for r in conn.execute("SELECT opportunity_id, kind, est_utc, est_method, est_ref FROM date_field")}
    existing_pred = {r["id"]: r for r in conn.execute(
        "SELECT id, conference_key, year, round_index, active FROM opportunity WHERE source='predicted'")}
    real_ids = {r["id"]: (r["conference_key"], r["year"], r["round_index"]) for r in conn.execute(
        "SELECT id, conference_key, year, round_index FROM opportunity WHERE source='ccfddl' AND active=1")}
    changed = 0
    replaced = 0
    with conn:
        for (oid, kind), est in estimates.items():
            new = (est["v"], est["method"], est["ref"]) if est else (None, None, None)
            if current.get((oid, kind), (None, None, None)) != new:
                changed += 1
                conn.execute("UPDATE date_field SET est_utc=?, est_method=?, est_ref=? "
                             "WHERE opportunity_id=? AND kind=?", new + (oid, kind))

        for pid, p in predicted.items():
            if pid in real_ids:
                continue  # a listed edition took this id
            conn.execute(
                """INSERT OR REPLACE INTO opportunity(id, conference_key, year, edition_id, round_index,
                   round_label, link, timezone, date_text, place, is_predicted, active, source,
                   collected_at, replaced_by) VALUES (?,?,?,NULL,?,?,NULL,?,NULL,NULL,1,1,'predicted',?,NULL)""",
                (pid, p["conference_key"], p["year"], p["round_index"], p["round_label"], p["timezone"], now))
            for kind in ("abstract", "full", "notification", "rebuttal"):
                est = p["dates"].get(kind)
                if est:
                    status = "predicted"
                elif kind == "abstract":
                    # 'missing' -> no separate abstract (same as the base edition); 'tbd' -> unknown
                    status = "missing" if p["abstract_status"] == "missing" else "tbd"
                else:
                    status = "missing"
                row = (est["v"], est["method"], est["ref"]) if est else (None, None, None)
                cur = conn.execute("UPDATE date_field SET raw=NULL, tz=?, source_utc=NULL, source_status=?, "
                                   "precision='date', est_utc=?, est_method=?, est_ref=? "
                                   "WHERE opportunity_id=? AND kind=?",
                                   (p["timezone"], status) + row + (pid, kind))
                if cur.rowcount == 0:
                    conn.execute("INSERT INTO date_field(opportunity_id, kind, tz, source_status, precision, "
                                 "est_utc, est_method, est_ref) VALUES (?,?,?,?,'date',?,?,?)",
                                 (pid, kind, p["timezone"], status) + row)

        # Predicted rows that are no longer wanted stay (plans may use them) but go
        # inactive; when a listed edition exists for that year, point to it.
        by_conf_year = defaultdict(dict)
        for rid, (conf, year, idx) in real_ids.items():
            by_conf_year[(conf, year)][idx] = rid
        for pid, row in existing_pred.items():
            if pid in predicted and pid not in real_ids:
                continue
            listed = by_conf_year.get((row["conference_key"], row["year"]))
            target = None
            if listed:
                target = listed.get(row["round_index"]) or listed[min(listed)]
                replaced += 1
            conn.execute("UPDATE opportunity SET active=0, replaced_by=? WHERE id=? AND source='predicted'",
                         (target, pid))
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('estimated_at', ?)", (now,))
    return {"estimate_changes": changed, "predicted": len(predicted), "replaced": replaced}
