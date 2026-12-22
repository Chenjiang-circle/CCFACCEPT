import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import feasibility as fz  # noqa: E402
from app.planning import NotFound, Planning  # noqa: E402
from app.workspace import candidate_pool  # noqa: E402

NOW = "2026-10-27T00:00:00Z"
DDL = "2027-08-31T15:59:59Z"


def d(v, s="published", p="datetime", m=False, r=None):
    if v is None:
        return {"v": None, "s": s if s != "published" else "unknown", "p": None, "m": m, "r": r or "missing"}
    return {"v": v, "s": s, "p": p, "m": m, "r": None}


def opp(oid, a=None, f=None, n=None, a_status=None, n_prec="datetime", est=()):
    """Build an opportunity info dict. a_status='none' marks 'no separate abstract'."""
    dates = {
        "abstract": d(a, "estimated" if "a" in est else "published") if a else
        {"v": None, "s": a_status or "unknown", "p": None, "m": False,
         "r": "assumed_no_abstract" if a_status == "none" else "tbd"},
        "full": d(f, "estimated" if "f" in est else "published") if f else d(None, r="tbd"),
        "notification": d(n, "estimated" if "n" in est else "published", n_prec) if n else d(None),
    }
    return {"id": oid, "title": oid, "year": 2027, "dates": dates}


def O(*args, **kw):
    return fz.Opp(opp(*args, **kw))


class HopTests(unittest.TestCase):
    def test_scenario6_abstract_vs_full_mode(self):
        # A notifies May 10; B abstract May 8, full paper May 15.
        a = O("A", f="2027-01-01T00:00:00Z", n="2027-05-10T00:00:00Z")
        b = O("B", a="2027-05-08T00:00:00Z", f="2027-05-15T00:00:00Z", n="2027-07-01T00:00:00Z")
        self.assertEqual(fz.hop(a, b, "abstract")["status"], "conflict")
        self.assertEqual(fz.hop(a, b, "full")["status"], "ok")
        plan = fz.evaluate_plan([a, b], "full", DDL, NOW)
        self.assertTrue(any("前置要求" in n for n in plan["notes"]))

    def test_equal_instant_is_ok(self):
        a = O("A", f="2027-01-01T00:00:00Z", n="2027-05-10T12:00:00Z")
        b = O("B", a="2027-05-10T12:00:00Z", f="2027-05-12T00:00:00Z", n="2027-07-01T00:00:00Z")
        self.assertEqual(fz.hop(a, b, "abstract")["status"], "ok")

    def test_day_precision_notification(self):
        # Notification announced "2027-05-10" (stored as 23:59:59 of that day).
        a = O("A", f="2027-01-01T00:00:00Z", n="2027-05-10T23:59:59Z", n_prec="date")
        same = O("B", a="2027-05-10T12:00:00Z", f="2027-05-20T00:00:00Z")
        before = O("C", a="2027-05-09T23:00:00Z", f="2027-05-20T00:00:00Z")
        after = O("D", a="2027-05-11T00:00:00Z", f="2027-05-20T00:00:00Z")
        self.assertEqual(fz.hop(a, same, "abstract")["status"], "sameday")
        self.assertEqual(fz.hop(a, before, "abstract")["status"], "conflict")
        self.assertEqual(fz.hop(a, after, "abstract")["status"], "ok")

    def test_no_abstract_falls_back_to_full(self):
        a = O("A", f="2027-01-01T00:00:00Z", n="2027-05-10T00:00:00Z")
        b = O("B", a_status="none", f="2027-05-15T00:00:00Z")
        h = fz.hop(a, b, "abstract")
        self.assertEqual(h["status"], "ok")
        self.assertTrue(h["assumed_no_abstract"])

    def test_tbd_abstract_is_unknown(self):
        a = O("A", f="2027-01-01T00:00:00Z", n="2027-05-10T00:00:00Z")
        b = O("B", a_status="unknown", f="2027-05-15T00:00:00Z")
        self.assertEqual(fz.hop(a, b, "abstract")["status"], "unknown")
        self.assertEqual(fz.hop(a, b, "full")["status"], "ok")

    def test_unknown_abstract_but_after_full_is_conflict(self):
        a = O("A", f="2027-01-01T00:00:00Z", n="2027-06-10T00:00:00Z")
        b = O("B", a_status="unknown", f="2027-05-15T00:00:00Z")
        self.assertEqual(fz.hop(a, b, "abstract")["status"], "conflict")

    def test_unknown_notification(self):
        a = O("A", f="2027-01-01T00:00:00Z")
        b = O("B", a="2027-05-08T00:00:00Z", f="2027-05-15T00:00:00Z")
        self.assertEqual(fz.hop(a, b, "abstract")["status"], "unknown")

    def test_estimates_are_marked(self):
        a = O("A", f="2027-01-01T00:00:00Z", n="2027-05-01T00:00:00Z", est=("n",))
        ok = O("B", a="2027-05-08T00:00:00Z", f="2027-05-15T00:00:00Z")
        bad = O("C", a="2027-04-08T00:00:00Z", f="2027-04-15T00:00:00Z")
        self.assertEqual(fz.hop(a, ok, "abstract")["status"], "estimated")
        h = fz.hop(a, bad, "abstract")
        self.assertEqual(h["status"], "conflict")
        self.assertTrue(h["by_estimate"])
        self.assertIn("按估算判断", h["message"])


class PlanTests(unittest.TestCase):
    def test_scenario9_ddl(self):
        late = O("A", f="2027-01-01T00:00:00Z", n="2027-09-10T00:00:00Z")
        self.assertEqual(fz.evaluate_plan([late], "abstract", DDL, NOW)["status"], "conflict")
        self.assertEqual(fz.evaluate_plan([late], "abstract", "2027-09-30T15:59:59Z", NOW)["status"], "ok")

    def test_open_check(self):
        open_ = O("A", a="2026-11-01T00:00:00Z", f="2026-11-08T00:00:00Z")
        abstract_passed = O("B", a="2026-10-20T00:00:00Z", f="2026-11-08T00:00:00Z")
        closed = O("C", a="2026-10-01T00:00:00Z", f="2026-10-08T00:00:00Z")
        self.assertEqual(fz.open_check(open_, "abstract", NOW)["status"], "ok")
        self.assertEqual(fz.open_check(abstract_passed, "abstract", NOW)["status"], "unknown")
        self.assertEqual(fz.open_check(abstract_passed, "full", NOW)["status"], "ok")
        self.assertEqual(fz.open_check(closed, "abstract", NOW)["status"], "conflict")

    def test_first_station_already_closed_is_only_a_note(self):
        submitted = O("A", f="2026-10-01T00:00:00Z", n="2027-01-10T00:00:00Z")
        res = fz.evaluate_plan([submitted], "abstract", DDL, NOW)
        self.assertEqual(res["status"], "ok")
        self.assertTrue(any("已截稿" in n for n in res["notes"]))

    def test_scenario7_insert_between(self):
        a = O("A", f="2026-11-15T00:00:00Z", n="2027-01-20T00:00:00Z")
        c = O("C", a="2027-05-01T00:00:00Z", f="2027-05-08T00:00:00Z", n="2027-07-01T00:00:00Z")
        b = O("B", a="2027-01-25T00:00:00Z", f="2027-02-01T00:00:00Z", n="2027-04-20T00:00:00Z")
        # E only fits after C2 of some other plan, nowhere in A->C.
        e = O("E", a="2027-07-20T00:00:00Z", f="2027-07-25T00:00:00Z", n="2027-10-01T00:00:00Z")
        opts = fz.insert_options([a, c], b, "abstract", DDL, NOW)
        self.assertEqual([o["status"] for o in opts], ["conflict", "ok", "conflict"])
        self.assertEqual(fz.classify(opts)["best_positions"], [1])
        self.assertEqual(fz.classify(fz.insert_options([a, c], e, "abstract", DDL, NOW))["status"], "conflict")

    def test_existing_conflict_stays_visible_after_insert(self):
        a = O("A", f="2026-11-15T00:00:00Z", n="2027-05-20T00:00:00Z")
        c = O("C", a="2027-05-01T00:00:00Z", f="2027-05-08T00:00:00Z", n="2027-07-01T00:00:00Z")
        x = O("X", a="2027-07-05T00:00:00Z", f="2027-07-10T00:00:00Z", n="2027-08-20T00:00:00Z")
        opts = fz.insert_options([a, c], x, "abstract", DDL, NOW)
        end = opts[2]
        self.assertEqual(end["status"], "ok")           # local checks pass
        self.assertEqual(end["plan_status"], "conflict")  # but A->C still conflicts

    def test_evaluate_paper_candidates(self):
        infos = {
            "A": opp("A", f="2026-11-15T00:00:00Z", n="2027-01-20T00:00:00Z"),
            "B": opp("B", a="2027-01-25T00:00:00Z", f="2027-02-01T00:00:00Z", n="2027-04-20T00:00:00Z"),
        }
        plans = [{"id": 1, "mode": "abstract", "items": ["A"]}]
        res = fz.evaluate_paper(plans, 1, ["A", "B"], infos, DDL, NOW)
        self.assertEqual(set(res["candidates"]), {"B"})  # members are not candidates
        self.assertEqual(res["candidates"]["B"]["status"], "ok")
        self.assertEqual(res["plans"][1]["status"], "ok")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pl = Planning(Path(self.tmp.name))
        self.paper = self.pl.ensure_paper(DDL)

    def tearDown(self):
        self.pl._conn.close()
        self.tmp.cleanup()

    def plan(self):
        st = self.pl.paper_state(self.paper)
        return next(p for p in st["plans"] if p["id"] == st["current_plan_id"])

    def test_first_paper_has_one_plan(self):
        st = self.pl.paper_state(self.paper)
        self.assertEqual(st["ddl"], DDL)
        self.assertEqual(len(st["plans"]), 1)
        self.assertEqual(self.pl.ensure_paper(DDL), self.paper)

    def test_items_ops_and_single_undo(self):
        pid = self.plan()["id"]
        for i, oid in enumerate(["A", "C"]):
            self.pl.edit_items(pid, "insert", oid, i)
        self.pl.edit_items(pid, "insert", "B", 1)
        self.assertEqual(self.plan()["items"], ["A", "B", "C"])
        self.pl.edit_items(pid, "move", "C", 0)
        self.assertEqual(self.plan()["items"], ["C", "A", "B"])
        self.assertTrue(self.pl.undo(pid))
        self.assertEqual(self.plan()["items"], ["A", "B", "C"])
        self.assertFalse(self.pl.undo(pid))
        self.pl.edit_items(pid, "replace", "D", target="B")
        self.assertEqual(self.plan()["items"], ["A", "D", "C"])
        with self.assertRaises(ValueError):
            self.pl.edit_items(pid, "insert", "A", 0)

    def test_copy_plan_and_edit_only_one(self):
        pid = self.plan()["id"]
        self.pl.edit_items(pid, "insert", "A", 0)
        self.pl.edit_items(pid, "insert", "B", 1)
        copy_id = self.pl.create_plan(self.paper, "方案 2", copy_from=pid)
        self.pl.edit_items(copy_id, "remove", "A")
        st = self.pl.paper_state(self.paper)
        items = {p["id"]: p["items"] for p in st["plans"]}
        self.assertEqual(items, {pid: ["A", "B"], copy_id: ["B"]})
        self.assertEqual(st["current_plan_id"], copy_id)

    def test_delete_last_plan_keeps_one(self):
        pid = self.plan()["id"]
        self.pl.delete_plan(pid)
        st = self.pl.paper_state(self.paper)
        self.assertEqual(len(st["plans"]), 1)
        self.assertNotEqual(st["plans"][0]["id"], pid)
        with self.assertRaises(NotFound):
            self.pl.update_plan(pid, {"name": "x"})

    def test_candidates_visibility_and_pool(self):
        self.pl.set_candidates(self.paper, ["A", "B", "C"], [])
        self.pl.set_visibility(self.paper, "B", "show")
        pid = self.plan()["id"]
        self.pl.edit_items(pid, "insert", "A", 0)
        other = self.pl.create_plan(self.paper, "方案 2")
        self.pl.edit_items(other, "insert", "Z", 0)
        self.pl.update_paper(self.paper, {"current_plan_id": pid})
        st = self.pl.paper_state(self.paper)
        self.assertEqual(st["visibility"], {"B": "show"})
        self.assertEqual(candidate_pool(st), ["B", "C", "Z"])
        self.pl.set_candidates(self.paper, [], ["B"])
        self.assertEqual(self.pl.paper_state(self.paper)["visibility"], {})

    def test_paper_updates_validate(self):
        with self.assertRaises(ValueError):
            self.pl.update_paper(self.paper, {"ddl": "tomorrow"})
        self.pl.update_paper(self.paper, {"smart_filter": True, "view": {"start": 1, "end": 2}})
        st = self.pl.paper_state(self.paper)
        self.assertTrue(st["smart_filter"])
        self.assertEqual(st["view"], {"start": 1, "end": 2})


if __name__ == "__main__":
    unittest.main()
