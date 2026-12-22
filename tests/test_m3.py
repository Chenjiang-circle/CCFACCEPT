import io
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from collector import ccfddl, estimate, store  # noqa: E402
from app import library  # noqa: E402
from app.planning import Planning  # noqa: E402

NOW = "2026-10-27T00:00:00Z"
DDL = "2027-08-31T15:59:59Z"

# Two-round conference: 2025 and 2026 listed; 2026 round 2 has TBD deadline and
# no notification; 2025 has notifications (gap 60 days for round 1).
YAML_2Y = """
- title: CONFX
  description: Conference X
  sub: AI
  rank:
    ccf: B
  dblp: confx
  confs:
    - year: 2025
      id: confx25
      timeline:
        - deadline: '2024-11-01 23:59:59'
          decision_deadline: '2024-12-31 23:59:59'
          comment: 'Cycle 1'
        - abstract_deadline: '2025-02-20 23:59:59'
          deadline: '2025-03-01 23:59:59'
          decision_deadline: '2025-05-01 23:59:59'
          comment: 'Cycle 2'
      timezone: AoE
    - year: 2026
      id: confx26
      timeline:
        - deadline: '2025-11-03 23:59:59'
          comment: 'Cycle 1'
        - abstract_deadline: TBD
          deadline: TBD
          comment: 'Cycle 2'
      timezone: AoE
"""


def archive(text):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        data = text.encode("utf-8")
        info = tarfile.TarInfo("ccf-deadlines-main/conference/AI/confx.yml")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def load(conn, text):
    confs, opps, _ = ccfddl.parse_conferences(ccfddl.read_archive(archive(text)))
    store.write_ccfddl(conn, [], confs, opps, [], [], "v")


class EstimateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = store.connect(Path(self.tmp.name))
        load(self.conn, YAML_2Y)
        self.result = estimate.apply(self.conn, NOW)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def eff(self, oid, kind):
        row = self.conn.execute("SELECT * FROM date_field WHERE opportunity_id=? AND kind=?", (oid, kind)).fetchone()
        return library.effective(row), row

    def test_norm_label(self):
        self.assertEqual(estimate.norm_label("Cycle 1; rebuttal Jan 26 - Feb 2"), "cycle rebuttal")

    def test_tbd_deadline_shifted_from_same_round(self):
        e, row = self.eff("AI/confx/2026#1", "full")
        self.assertEqual((e["s"], e["v"]), ("estimated", "2026-03-02T11:59:59Z"))
        self.assertIn("2025 届", row["est_method"])
        a, _ = self.eff("AI/confx/2026#1", "abstract")
        self.assertEqual(a["s"], "estimated")

    def test_notification_from_gap(self):
        e, row = self.eff("AI/confx/2026#0", "notification")
        self.assertEqual(e["s"], "estimated")
        self.assertEqual(e["v"][:10], "2026-01-03")  # 2025-11-03 23:59 AoE = 11-04 UTC, + 60 days
        self.assertIn("间隔", row["est_method"])

    def test_published_values_untouched(self):
        e, row = self.eff("AI/confx/2025#0", "notification")
        self.assertEqual(e["s"], "published")
        self.assertIsNone(row["est_utc"])

    def test_predicted_edition(self):
        rows = self.conn.execute("SELECT id, is_predicted, active FROM opportunity WHERE source='predicted'").fetchall()
        ids = {r["id"] for r in rows}
        self.assertIn("AI/confx/2027#0", ids)  # 2026 cycle 1 shifted: 2026-11-04, inside horizon
        self.assertNotIn("AI/confx/2027#1", ids)  # base round has no published deadline
        full, _ = self.eff("AI/confx/2027#0", "full")
        self.assertEqual((full["s"], full["v"][:10]), ("estimated", "2026-11-04"))
        abstract, _ = self.eff("AI/confx/2027#0", "abstract")
        self.assertEqual(abstract["s"], "none")  # base round had no abstract deadline

    def test_listed_edition_replaces_prediction(self):
        listed = YAML_2Y + """    - year: 2027
      id: confx27
      timeline:
        - deadline: '2026-11-10 23:59:59'
          comment: 'Cycle 1'
      timezone: AoE
"""
        load(self.conn, listed)
        estimate.apply(self.conn, NOW)
        row = self.conn.execute("SELECT source, is_predicted, active FROM opportunity WHERE id='AI/confx/2027#0'").fetchone()
        self.assertEqual((row["source"], row["is_predicted"], row["active"]), ("ccfddl", 0, 1))
        full, _ = self.eff("AI/confx/2027#0", "full")
        self.assertEqual((full["s"], full["v"][:10]), ("published", "2026-11-11"))

    def test_replaced_prediction_with_other_round_points_to_listed(self):
        with self.conn:  # simulate an old predicted round that the listed edition does not have
            self.conn.execute("INSERT INTO opportunity(id, conference_key, year, round_index, is_predicted, active, "
                              "source) VALUES ('AI/confx/2027#5', 'AI/confx', 2027, 5, 1, 1, 'predicted')")
        listed = YAML_2Y + """    - year: 2027
      id: confx27
      timeline:
        - deadline: '2026-11-10 23:59:59'
      timezone: AoE
"""
        load(self.conn, listed)
        estimate.apply(self.conn, NOW)
        self.assertEqual(library.replacements(self.conn, ["AI/confx/2027#5"]), {"AI/confx/2027#5": "AI/confx/2027#0"})

    def test_manual_value_survives_estimates(self):
        store.set_manual(self.conn, "AI/confx/2026#0", "notification", "2026-01-20T00:00:00Z", "date")
        estimate.apply(self.conn, NOW)
        e, _ = self.eff("AI/confx/2026#0", "notification")
        self.assertEqual((e["v"], e["m"]), ("2026-01-20T00:00:00Z", True))
        store.set_manual(self.conn, "AI/confx/2026#0", "notification", None, None)
        e, _ = self.eff("AI/confx/2026#0", "notification")
        self.assertEqual((e["s"], e["m"]), ("estimated", False))


class PaperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pl = Planning(Path(self.tmp.name))
        self.first = self.pl.ensure_paper(DDL)

    def tearDown(self):
        self.pl._conn.close()
        self.tmp.cleanup()

    def test_papers_keep_own_ddl_and_plans(self):
        second = self.pl.create_paper("论文二", "2027-06-30T15:59:59Z")
        self.pl.set_current(second)
        self.assertEqual(self.pl.ensure_paper(DDL), second)
        s1, s2 = self.pl.paper_state(self.first), self.pl.paper_state(second)
        self.assertEqual((s1["ddl"], s2["ddl"]), (DDL, "2027-06-30T15:59:59Z"))
        self.assertNotEqual(s1["plans"][0]["id"], s2["plans"][0]["id"])

    def test_delete_paper(self):
        second = self.pl.create_paper("论文二", DDL)
        self.pl.set_current(second)
        self.assertEqual(self.pl.delete_paper(second, DDL), self.first)
        self.assertEqual([p["id"] for p in self.pl.papers()], [self.first])
        # deleting the last paper creates a fresh one
        new = self.pl.delete_paper(self.first, DDL)
        self.assertEqual([p["id"] for p in self.pl.papers()], [new])

    def test_migrate_and_references(self):
        plan = self.pl.paper_state(self.first)["plans"][0]["id"]
        self.pl.edit_items(plan, "insert", "A", 0)
        self.pl.edit_items(plan, "insert", "P", 1)
        self.pl.set_candidates(self.first, ["P", "Q"], [])
        self.assertEqual(self.pl.references("P"), [{"paper_id": self.first, "paper": "我的论文",
                                                     "plans": ["方案 1"], "candidate": True}])
        changed = self.pl.migrate(self.first, {"P": "R"})
        st = self.pl.paper_state(self.first)
        self.assertEqual(changed, ["方案 1"])
        self.assertEqual(st["plans"][0]["items"], ["A", "R"])
        self.assertEqual(sorted(st["candidates"]), ["Q", "R"])
        self.assertFalse(st["plans"][0]["can_undo"])


if __name__ == "__main__":
    unittest.main()
