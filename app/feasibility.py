"""Timing checks for submission plans (requirements section 6).

A plan is an ordered list of submission opportunities. Moving from A to B needs
n(A) <= g(B): A's final notification no later than B's gate, where the gate is the
abstract deadline (abstract mode) or the full-paper deadline (full mode).

Statuses, best to worst:
  ok         all dates published/manual and the timing holds
  sameday    holds, but a day-precision notification falls on the gate's day
  estimated  holds only with estimated dates
  unknown    a needed date (or a prerequisite) is unknown
  conflict   cannot hold with the current effective dates
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Sequence

ORDER = ("conflict", "unknown", "estimated", "sameday", "ok")  # worst -> best
RANK = {s: i for i, s in enumerate(ORDER)}
LABEL = {"ok": "可衔接", "sameday": "可衔接（同日）", "estimated": "按估算可衔接",
         "unknown": "无法判断", "conflict": "冲突"}
DAY = 86399  # seconds from 00:00:00 to 23:59:59
BJ = timezone(timedelta(hours=8))


def worst(statuses) -> str:
    statuses = list(statuses)
    return min(statuses, key=RANK.__getitem__) if statuses else "ok"


def best(statuses) -> str:
    statuses = list(statuses)
    return max(statuses, key=RANK.__getitem__) if statuses else "unknown"


def _secs(iso: Optional[str]) -> Optional[int]:
    if not iso:
        return None
    t = iso[:-1] + "+00:00" if iso.endswith("Z") else iso
    return int(datetime.fromisoformat(t).timestamp())


def fmt(iso: Optional[str], precision: Optional[str] = "datetime") -> str:
    """Beijing-time text used in messages."""
    s = _secs(iso)
    if s is None:
        return "未知"
    d = datetime.fromtimestamp(s, BJ)
    return d.strftime("%Y-%m-%d") if precision == "date" else d.strftime("%Y-%m-%d %H:%M")


def _is_est(eff: dict) -> bool:
    return eff.get("s") == "estimated" and not eff.get("m")


class Opp:
    """An opportunity with its effective dates (see app.library.effective)."""

    def __init__(self, info: dict):
        self.id = info["id"]
        label = "{} {}".format(info.get("title", self.id), info.get("year", "")).strip()
        if info.get("round_label"):
            rl = info["round_label"]
            label += " · " + (rl if len(rl) <= 24 else rl[:23] + "…")
        self.label = label
        d = info.get("dates") or {}
        empty = {"v": None, "s": "unknown", "m": False, "p": None, "r": "missing"}
        self.a = d.get("abstract") or empty
        self.f = d.get("full") or empty
        self.n = d.get("notification") or empty

    def gate(self, mode: str) -> dict:
        """Return {'v', 'p', 'est', 'kind', 'assumed'} or {'v': None, 'why'} if unknown."""
        if mode == "full":
            if self.f.get("v"):
                return {"v": self.f["v"], "p": self.f.get("p"), "est": _is_est(self.f),
                        "kind": "full", "assumed": False}
            return {"v": None, "why": "{} 全文截止{}".format(self.label, _why(self.f))}
        if self.a.get("v"):
            return {"v": self.a["v"], "p": self.a.get("p"), "est": _is_est(self.a),
                    "kind": "abstract", "assumed": False}
        if self.a.get("s") == "none":
            if self.f.get("v"):
                return {"v": self.f["v"], "p": self.f.get("p"), "est": _is_est(self.f),
                        "kind": "full", "assumed": True}
            return {"v": None, "why": "{} 全文截止{}".format(self.label, _why(self.f))}
        return {"v": None, "why": "{} 摘要截止{}".format(self.label, _why(self.a))}


def _why(eff: dict) -> str:
    return "待定（TBD）" if eff.get("r") == "tbd" else "未知"


def _gate_name(g: dict) -> str:
    if g["kind"] == "abstract":
        return "摘要截止"
    return "全文截止（按无摘要处理）" if g.get("assumed") else "全文截止"


def _compare_notification(n: dict, limit_iso: str, limit_est: bool):
    """Compare a notification with a limit instant. Returns (status, sameday?)."""
    lim = _secs(limit_iso)
    end = _secs(n["v"])
    est = _is_est(n) or limit_est
    if n.get("p") == "date":
        # The source names only the day: it can arrive anywhere from 00:00 to 23:59:59.
        start = end - DAY
        if end <= lim:
            return ("estimated" if est else "ok"), False
        if start > lim:
            return "conflict", False
        return ("estimated" if est else "sameday"), True
    if end <= lim:
        return ("estimated" if est else "ok"), False
    return "conflict", False


def hop(a: Opp, b: Opp, mode: str) -> dict:
    """Check moving from a (rejected) to b."""
    out = {"type": "hop", "from": a.id, "to": b.id}
    if not a.n.get("v"):
        out.update(status="unknown", message="{} 结果通知日期{}，无法判断能否转投 {}".format(
            a.label, _why(a.n), b.label))
        return out
    g = b.gate(mode)
    if not g["v"]:
        # An unknown abstract deadline is still no later than the full deadline, so a
        # notification after the full deadline is a definite conflict.
        if mode == "abstract" and b.f.get("v"):
            status, _ = _compare_notification(a.n, b.f["v"], _is_est(b.f))
            if status == "conflict":
                msg = "{} 通知 {} 晚于 {} 全文截止 {}（摘要截止未知，但不会晚于全文截止）".format(
                    a.label, fmt(a.n["v"], a.n.get("p")), b.label, fmt(b.f["v"]))
                by_est = _is_est(a.n) or _is_est(b.f)
                if by_est:
                    msg += "（按估算判断）"
                out.update(status="conflict", message=msg, by_estimate=by_est)
                return out
        out.update(status="unknown", message=g["why"] + "，无法判断")
        return out
    status, sameday = _compare_notification(a.n, g["v"], g["est"])
    by_est = _is_est(a.n) or g["est"]
    n_txt = "{} 通知 {}".format(a.label, fmt(a.n["v"], a.n.get("p")))
    g_txt = "{} {} {}".format(b.label, _gate_name(g), fmt(g["v"], g.get("p")))
    if status == "conflict":
        msg = "{} 晚于 {}".format(n_txt, g_txt)
        if by_est:
            msg += "（按估算判断）"
    elif sameday:
        msg = "{} 与 {} 在同一天，请核对具体时刻".format(n_txt, g_txt)
    else:
        msg = "{} 不晚于 {}".format(n_txt, g_txt)
        if status == "estimated":
            msg += "（使用估算日期）"
    if g.get("assumed"):
        msg += "；{} 来源未列出摘要截止，按无摘要处理".format(b.label)
    out.update(status=status, message=msg, by_estimate=by_est and status == "conflict",
               assumed_no_abstract=bool(g.get("assumed")))
    return out


def ddl_check(last: Opp, ddl_iso: str) -> dict:
    out = {"type": "ddl", "opp": last.id}
    if not last.n.get("v"):
        out.update(status="unknown", message="{} 结果通知日期{}，无法判断是否赶得上 DDL".format(
            last.label, _why(last.n)))
        return out
    status, sameday = _compare_notification(last.n, ddl_iso, False)
    n_txt = "{} 通知 {}".format(last.label, fmt(last.n["v"], last.n.get("p")))
    if status == "conflict":
        msg = "{} 晚于 DDL {}".format(n_txt, fmt(ddl_iso))
        if _is_est(last.n):
            msg += "（按估算判断）"
    elif sameday:
        msg = "{} 与 DDL 同一天，请核对具体时刻".format(n_txt)
    else:
        msg = "{} 早于 DDL {}".format(n_txt, fmt(ddl_iso, "date"))
    out.update(status=status, message=msg)
    return out


def open_check(x: Opp, mode: str, now_iso: str) -> dict:
    """Is x still open for a new submission? (applies to newly inserted opportunities)"""
    out = {"type": "open", "opp": x.id}
    now = _secs(now_iso)
    f = _secs(x.f.get("v"))
    if mode == "full":
        if f is None:
            out.update(status="unknown", message="{} 全文截止{}".format(x.label, _why(x.f)))
        elif f >= now:
            out.update(status="estimated" if _is_est(x.f) else "ok", message="{} 尚未截稿".format(x.label))
        else:
            out.update(status="conflict", message="{} 已于 {} 截稿".format(x.label, fmt(x.f["v"])))
        return out
    g = x.gate("abstract")
    if not g["v"]:
        out.update(status="unknown", message=g["why"])
        return out
    if _secs(g["v"]) >= now:
        out.update(status="estimated" if g["est"] else "ok", message="{} 尚未截稿".format(x.label))
    elif g["kind"] == "abstract" and f is not None and f >= now:
        out.update(status="unknown", message="{} 摘要已于 {} 截止，全文尚未截止：需已注册摘要（前置条件待确认）".format(
            x.label, fmt(g["v"])))
    else:
        out.update(status="conflict", message="{} 已于 {} 截稿".format(x.label, fmt(g["v"])))
    return out


def evaluate_plan(items: Sequence[Opp], mode: str, ddl_iso: str, now_iso: str) -> dict:
    """Validate a whole plan: every hop plus the final DDL check."""
    checks = [hop(items[i], items[i + 1], mode) for i in range(len(items) - 1)]
    if items:
        checks.append(ddl_check(items[-1], ddl_iso))
    notes = []
    if items:
        first = items[0]
        f = _secs(first.f.get("v"))
        if f is not None and f < _secs(now_iso):
            notes.append("{} 已截稿：视为已经投出或正在审稿".format(first.label))
    if mode == "full":
        notes.append("全文模式假设已满足提前注册摘要等前置要求")
    status = worst(c["status"] for c in checks) if items else "empty"
    return {"status": status, "checks": checks, "notes": notes}


def insert_options(items: Sequence[Opp], x: Opp, mode: str, ddl_iso: str, now_iso: str,
                   with_plan: bool = True) -> List[dict]:
    """All k+1 insertion positions of x into items.

    'status' covers only the checks the insertion touches (x still open, the hops
    into and out of x, and the DDL when x becomes last). 'plan_status' re-checks the
    whole resulting plan, so an existing conflict elsewhere is never hidden; pass
    with_plan=False to skip it when scanning the whole library.
    """
    out = []
    k = len(items)
    still_open = open_check(x, mode, now_iso)
    for pos in range(k + 1):
        local = [still_open]
        if pos > 0:
            local.append(hop(items[pos - 1], x, mode))
        if pos < k:
            local.append(hop(x, items[pos], mode))
        else:
            local.append(ddl_check(x, ddl_iso))
        option = {"position": pos, "status": worst(c["status"] for c in local), "checks": local}
        if with_plan:
            new_items = list(items[:pos]) + [x] + list(items[pos:])
            option["plan_status"] = evaluate_plan(new_items, mode, ddl_iso, now_iso)["status"]
        out.append(option)
    return out


def classify(options: List[dict]) -> dict:
    """Candidate summary: best position, plus a reason when nothing works."""
    if not options:
        return {"status": "unknown", "best_positions": [], "message": "无可用位置"}
    top = best(o["status"] for o in options)
    positions = [o["position"] for o in options if o["status"] == top]
    msg = None
    if top in ("conflict", "unknown"):
        pick = next(o for o in options if o["status"] == top)
        bad = [c["message"] for c in pick["checks"] if c["status"] == top]
        msg = bad[0] if bad else None
    return {"status": top, "best_positions": positions, "message": msg}


def evaluate_paper(plans: List[dict], current_plan_id: Optional[int], candidate_ids: Sequence[str],
                   infos: Dict[str, dict], ddl_iso: str, now_iso: str) -> dict:
    """Plans: [{'id', 'mode', 'items': [opp ids]}]. infos: id -> opportunity info."""
    opps = {i: Opp(info) for i, info in infos.items()}
    missing = [i for p in plans for i in p["items"] if i not in opps]
    for i in missing:  # referenced but gone from the library: keep it, all dates unknown
        opps[i] = Opp({"id": i, "title": i})
    plan_results = {}
    for p in plans:
        plan_results[p["id"]] = evaluate_plan([opps[i] for i in p["items"]], p["mode"], ddl_iso, now_iso)
    candidates = {}
    current = next((p for p in plans if p["id"] == current_plan_id), None)
    if current is not None:
        members = [opps[i] for i in current["items"]]
        member_ids = set(current["items"])
        for cid in candidate_ids:
            if cid in member_ids or cid not in opps:
                continue
            opts = insert_options(members, opps[cid], current["mode"], ddl_iso, now_iso)
            c = classify(opts)
            c["plan_issue"] = c["status"] not in ("conflict", "unknown") and all(
                o["plan_status"] in ("conflict", "unknown") for o in opts if o["position"] in c["best_positions"])
            candidates[cid] = c
    return {"plans": plan_results, "candidates": candidates, "labels": LABEL}
