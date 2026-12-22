"""Builds the planner state the front-end renders: the current paper, its plans,
candidates and the timing evaluation, recomputed on every request so results never
go stale after a mode, DDL, plan or date change."""
from __future__ import annotations

from collector.timeutil import now_iso

from . import feasibility, library


def candidate_pool(paper: dict) -> list:
    """Opportunities shown in the candidate area: checked ones plus members of other
    plans, minus members of the current plan (requirements 5.3)."""
    current = next((p for p in paper["plans"] if p["id"] == paper["current_plan_id"]), None)
    current_items = set(current["items"]) if current else set()
    pool = list(paper["candidates"])
    for p in paper["plans"]:
        if current is not None and p["id"] == current["id"]:
            continue
        pool.extend(p["items"])
    seen, out = set(), []
    for oid in pool:
        if oid not in seen and oid not in current_items:
            seen.add(oid)
            out.append(oid)
    return out


def build(app, paper_id: int = None) -> dict:
    planning = app.planning
    if paper_id is None:
        paper_id = planning.ensure_paper(app.settings.get("default_ddl"))
    notices = _migrate_replaced(app, paper_id)
    paper = planning.paper_state(paper_id)
    pool = candidate_pool(paper)
    ids = set(pool)
    for p in paper["plans"]:
        ids.update(p["items"])
    infos = library.load_infos(app.library(), ids)
    now = now_iso()
    evaluation = feasibility.evaluate_paper(paper["plans"], paper["current_plan_id"], pool, infos,
                                            paper["ddl"], now)
    return {"now": now, "papers": planning.papers(), "paper": paper, "pool": pool,
            "evaluation": evaluation, "notices": notices}


def _migrate_replaced(app, paper_id: int) -> list:
    """Predicted editions replaced by listed ones: move plan references over."""
    ids = app.planning.referenced_ids(paper_id)
    mapping = library.replacements(app.library(), ids)
    if not mapping:
        return []
    plans = app.planning.migrate(paper_id, mapping)
    infos = library.load_infos(app.library(), list(mapping) + list(mapping.values()))
    label = lambda i: "{} {}".format(infos[i]["title"], infos[i]["year"]) if i in infos else i
    names = "、".join(sorted({label(n) for n in mapping.values()}))
    msg = "{} 已公布正式届次，预测届次已替换为正式日期".format(names)
    if plans:
        msg += "（受影响方案：{}）".format("、".join(plans))
    return [msg]


def library_fit(app, paper_id: int) -> dict:
    """How every opportunity that is still open relates to the paper's current plan.

    Lets the conference table answer "what can I submit to next" without the user
    having to tick candidates first. Closed opportunities are left out.
    """
    paper = app.planning.paper_state(paper_id)
    current = next((p for p in paper["plans"] if p["id"] == paper["current_plan_id"]), None)
    if current is None:
        raise ValueError("no current plan")
    now = now_iso()
    conn = app.library()
    infos = library.load_infos(conn, library.current_ids(conn, int(now[:4]) - 1) + current["items"])
    members = [feasibility.Opp(infos.get(i) or {"id": i, "title": i}) for i in current["items"]]
    in_plan = set(current["items"])
    items = {}
    for oid, info in infos.items():
        full = info["dates"]["full"]["v"]
        if oid in in_plan or (full and full < now):
            continue
        opts = feasibility.insert_options(members, feasibility.Opp(info), current["mode"],
                                          paper["ddl"], now, with_plan=False)
        c = feasibility.classify(opts)
        items[oid] = {"s": c["status"], "p": c["best_positions"], "m": c["message"]}
    return {"plan_id": current["id"], "items": items}


def insert_options(app, paper_id: int, opportunity_id: str) -> dict:
    """Insertion positions of one opportunity into the paper's current plan."""
    paper = app.planning.paper_state(paper_id)
    current = next((p for p in paper["plans"] if p["id"] == paper["current_plan_id"]), None)
    if current is None:
        raise ValueError("no current plan")
    infos = library.load_infos(app.library(), list(current["items"]) + [opportunity_id])
    if opportunity_id not in infos:
        raise ValueError("unknown opportunity")
    opps = {i: feasibility.Opp(v) for i, v in infos.items()}
    members = [opps.get(i) or feasibility.Opp({"id": i, "title": i}) for i in current["items"]]
    if opportunity_id in current["items"]:
        return {"plan_id": current["id"], "in_plan": True, "options": []}
    opts = feasibility.insert_options(members, opps[opportunity_id], current["mode"], paper["ddl"], now_iso())
    return {"plan_id": current["id"], "in_plan": False, "options": opts,
            "summary": feasibility.classify(opts)}
