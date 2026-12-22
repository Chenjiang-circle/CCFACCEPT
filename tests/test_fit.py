"""The whole-library fit scan must agree with the per-opportunity insertion check."""
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import workspace  # noqa: E402
from app.planning import Planning  # noqa: E402
from collector import store  # noqa: E402

NOW = "2026-10-27T00:00:00Z"
DDL = "2027-08-31T15:59:59Z"
OPPS = {  # id: (year, active, full, notification)
    "first": (2027, 1, "2026-11-15T00:00:00Z", "2027-01-20T00:00:00Z"),
    "follows": (2027, 1, "2027-02-01T00:00:00Z", "2027-05-01T00:00:00Z"),
    "clash": (2027, 1, "2027-01-10T00:00:00Z", "2027-03-01T00:00:00Z"),
    "too_late": (2028, 1, "2027-06-01T00:00:00Z", "2027-10-01T00:00:00Z"),
    "no_result_date": (2027, 1, "2027-02-01T00:00:00Z", None),
    "closed": (2026, 1, "2026-05-01T00:00:00Z", "2026-08-01T00:00:00Z"),
    "removed": (2027, 0, "2027-02-01T00:00:00Z", "2027-05-01T00:00:00Z"),
}


class FitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = Path(self.tmp.name)
        self.conn = store.connect(path)
        self.pl = Planning(path)
        with self.conn:
            for oid, (year, active, full, notif) in OPPS.items():
                self.conn.execute("INSERT INTO conference(key, title) VALUES (?,?)", (oid, oid))
                self.conn.execute("INSERT INTO opportunity(id, conference_key, year, round_index, active) "
                                  "VALUES (?,?,?,0,?)", (oid, oid, year, active))
                for kind, v in (("full", full), ("notification", notif)):
                    self.conn.execute(
                        "INSERT INTO date_field(opportunity_id, kind, source_utc, source_status, precision) "
                        "VALUES (?,?,?,?,'datetime')", (oid, kind, v, "published" if v else "missing"))
                self.conn.execute("INSERT INTO date_field(opportunity_id, kind, source_status) "
                                  "VALUES (?,'abstract','missing')", (oid,))
        self.app = types.SimpleNamespace(planning=self.pl, library=lambda: self.conn)
        self.paper = self.pl.ensure_paper(DDL)
        self.plan = self.pl.paper_state(self.paper)["current_plan_id"]
        clock = mock.patch.object(workspace, "now_iso", lambda: NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def tearDown(self):
        self.pl._conn.close()
        self.conn.close()
        self.tmp.cleanup()

    def test_scan_matches_insert_options(self):
        self.pl.edit_items(self.plan, "insert", "first")
        fit = workspace.library_fit(self.app, self.paper)["items"]
        self.assertEqual({k: v["s"] for k, v in fit.items()},
                         {"follows": "ok", "clash": "conflict", "too_late": "conflict", "no_result_date": "unknown"})
        self.assertEqual(fit["follows"]["p"], [1])
        for oid, got in fit.items():
            one = workspace.insert_options(self.app, self.paper, oid)["summary"]
            self.assertEqual((got["s"], got["p"], got["m"]),
                             (one["status"], one["best_positions"], one["message"]))

    def test_empty_plan(self):
        fit = workspace.library_fit(self.app, self.paper)["items"]
        self.assertEqual(fit["clash"]["s"], "ok")
        self.assertEqual(fit["too_late"]["s"], "conflict")
        self.assertNotIn("closed", fit)
        self.assertNotIn("removed", fit)


if __name__ == "__main__":
    unittest.main()
