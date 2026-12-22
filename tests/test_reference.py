import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from collector import estimate, reference, store  # noqa: E402
from app import library  # noqa: E402
from test_m3 import YAML_2Y, load  # noqa: E402

NOW = "2026-10-27T00:00:00Z"


def entry(label, iso, evidence=""):
    return {"label": label, "evidence": evidence or label, "source_url": "https://example.org/confx25",
            "date_values": [{"raw": iso, "date_iso": iso, "year_explicit": True, "is_range": False}]}


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = store.connect(Path(self.tmp.name))
        # 2026 cycle 1: full deadline 2025-11-03 (AoE), no notification in CCFDDL.
        load(self.conn, YAML_2Y)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def crawl(self, notifications, abstracts=()):
        return {"conferences": [{"catalog_conference_id": "AI/confx", "previous_edition_year": 2026,
                                 "dates": {"acceptance_notification": list(notifications),
                                           "abstract_deadline": list(abstracts)}}]}

    def test_pairs_final_notification_and_skips_noise(self):
        data = self.crawl([
            entry("Workshop notification", "2025-12-01"),
            entry("Phase 1 notification (early reject)", "2025-12-05"),
            entry("Notification", "2026-01-10"),
            entry("Final notification", "2026-01-20"),
            entry("Notification", "2027-01-10"),  # wrong year: far outside the window
        ])
        rows, stats = reference.pair(self.conn, data)
        notes = [r for r in rows if r[0] == "AI/confx/2026#0" and r[1] == "notification"]
        self.assertEqual(len(notes), 1)
        self.assertTrue(notes[0][2].startswith("2026-01-21"))  # 2026-01-20 23:59:59 AoE in UTC
        self.assertEqual(notes[0][3], "Final notification")

    def test_abstract_must_precede_full_deadline(self):
        data = self.crawl([], [entry("Abstract registration", "2025-10-27"),
                               entry("Abstract registration", "2026-02-01")])
        rows, _ = reference.pair(self.conn, data)
        abstracts = [r for r in rows if r[1] == "abstract"]
        self.assertEqual([(r[0], r[2][:10]) for r in abstracts], [("AI/confx/2026#0", "2025-10-28")])

    def test_estimates_use_crawl_and_say_so(self):
        import json
        path = Path(self.tmp.name) / "crawl.json"
        path.write_text(json.dumps(self.crawl([entry("Notification", "2026-01-10")],
                                              [entry("Abstract registration", "2025-10-27")])), encoding="utf-8")
        self.assertEqual(reference.import_file(self.conn, path)["status"], "imported")
        self.assertEqual(reference.import_file(self.conn, path)["status"], "unchanged")
        estimate.apply(self.conn, NOW)
        row = self.conn.execute("SELECT * FROM date_field WHERE opportunity_id='AI/confx/2026#0' AND kind='notification'").fetchone()
        eff = library.effective(row)
        self.assertEqual((eff["s"], eff["v"][:10]), ("estimated", "2026-01-11"))
        self.assertIn("自动抓取，待核验", row["est_method"])
        # The predicted 2027 cycle 1 takes the crawled lead times: abstract 7 days and
        # notification 68 days around its full deadline 2026-11-04.
        n = self.conn.execute("SELECT * FROM date_field WHERE opportunity_id='AI/confx/2027#0' AND kind='notification'").fetchone()
        a = self.conn.execute("SELECT * FROM date_field WHERE opportunity_id='AI/confx/2027#0' AND kind='abstract'").fetchone()
        self.assertTrue(n["est_method"].startswith("按往届估算"))
        self.assertEqual(n["est_utc"][:10], "2027-01-11")
        self.assertEqual(library.effective(a)["s"], "estimated")
        self.assertEqual(a["est_utc"][:10], "2026-10-28")
        self.assertTrue(n["est_ref"].startswith("https://"))


if __name__ == "__main__":
    unittest.main()
