import io
import sys
import tarfile
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from collector import ccfddl, openaccept, store  # noqa: E402
from collector.timeutil import parse_source_datetime, tz_offset  # noqa: E402
from app import library  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"

CONF_YAML = """
- title: TESTC
  description: Test Conference
  sub: AI
  rank:
    ccf: A
  dblp: testc
  confs:
    - year: 2027
      id: testc27
      link: https://example.org/testc27
      timeline:
        - abstract_deadline: '2026-11-01 23:59:59'
          deadline: '2026-11-08 23:59:59'
          decision_deadline: '2027-02-01 23:59:59'
          comment: 'Cycle 1'
        - deadline: TBD
          comment: 'Cycle 2'
      timezone: AoE
      date: May 1-3, 2027
      place: Somewhere
"""

RATES_YAML = """
- title: TESTC
  accept_rates:
    - year: 2026
      submitted: 1000
      accepted: 250
      str: 25%
      rate: 0.25
      source: https://example.org/stats
"""


def make_archive(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo("ccf-deadlines-main/" + name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        evil = tarfile.TarInfo("ccf-deadlines-main/../../evil.yml")
        evil.size = 1
        tar.addfile(evil, io.BytesIO(b"x"))
    return buf.getvalue()


class TimeTests(unittest.TestCase):
    def test_aoe_to_utc(self):
        self.assertEqual(parse_source_datetime("2026-11-08 23:59:59", "AoE"),
                         ("2026-11-09T11:59:59Z", "published"))

    def test_utc_offsets(self):
        self.assertEqual(parse_source_datetime("2026-01-01 08:00:00", "UTC+8")[0], "2026-01-01T00:00:00Z")
        self.assertEqual(parse_source_datetime("2026-01-01 00:00:00", "UTC")[0], "2026-01-01T00:00:00Z")

    def test_pacific_dst(self):
        self.assertEqual(tz_offset("PT", datetime(2026, 7, 1)).total_seconds(), -7 * 3600)
        self.assertEqual(tz_offset("PT", datetime(2026, 12, 1)).total_seconds(), -8 * 3600)

    def test_tbd_missing_invalid(self):
        self.assertEqual(parse_source_datetime("TBD", "AoE"), (None, "tbd"))
        self.assertEqual(parse_source_datetime(None, "AoE"), (None, "missing"))
        self.assertEqual(parse_source_datetime("next week", "AoE"), (None, "invalid"))
        self.assertEqual(parse_source_datetime("2026-01-01 00:00:00", "Mars"), (None, "invalid"))


class CcfddlTests(unittest.TestCase):
    def setUp(self):
        self.files = ccfddl.read_archive(make_archive({
            "conference/AI/testc.yml": CONF_YAML,
            "conference/types.yml": "- name: 人工智能\n  name_en: AI\n  sub: AI\n",
            "accept_rates/AI/testc.yml": RATES_YAML,
            "src/other.rs": "ignored",
        }))

    def test_archive_filters_members(self):
        self.assertEqual(sorted(self.files), ["accept_rates/AI/testc.yml", "conference/AI/testc.yml",
                                              "conference/types.yml"])

    def test_parse_rounds_and_dates(self):
        confs, opps, issues = ccfddl.parse_conferences(self.files)
        self.assertEqual([c["key"] for c in confs], ["AI/testc"])
        self.assertEqual([o["id"] for o in opps], ["AI/testc/2027#0", "AI/testc/2027#1"])
        first, second = opps
        self.assertEqual(first["dates"]["full"]["value_utc"], "2026-11-09T11:59:59Z")
        self.assertEqual(first["dates"]["notification"]["precision"], "date")
        self.assertEqual(second["dates"]["full"]["status"], "tbd")
        self.assertEqual(second["dates"]["abstract"]["status"], "missing")
        self.assertEqual(issues, [])

    def test_accept_rates_follow_file_path(self):
        rates, issues = ccfddl.parse_accept_rates(self.files, {"AI/testc"})
        self.assertEqual(len(rates), 1)
        self.assertEqual(rates[0]["conference_key"], "AI/testc")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = store.connect(Path(self.tmp.name))
        files = ccfddl.read_archive(make_archive({"conference/AI/testc.yml": CONF_YAML}))
        self.confs, self.opps, _ = ccfddl.parse_conferences(files)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_refresh_keeps_manual_value_and_logs_change(self):
        store.write_ccfddl(self.conn, [], self.confs, self.opps, [], [], "v1")
        with self.conn:
            self.conn.execute("UPDATE date_field SET manual_utc='2027-01-15T00:00:00Z' "
                              "WHERE opportunity_id='AI/testc/2027#0' AND kind='notification'")
        self.opps[0]["dates"]["notification"]["value_utc"] = "2027-02-10T11:59:59Z"
        summary = store.write_ccfddl(self.conn, [], self.confs, self.opps, [], [], "v2")
        self.assertEqual(summary["changes"], 1)
        row = self.conn.execute("SELECT * FROM date_field WHERE opportunity_id='AI/testc/2027#0' "
                                "AND kind='notification'").fetchone()
        self.assertEqual(row["manual_utc"], "2027-01-15T00:00:00Z")
        self.assertEqual(row["source_utc"], "2027-02-10T11:59:59Z")
        eff = library.effective(row)
        self.assertEqual((eff["v"], eff["s"], eff["m"]), ("2027-01-15T00:00:00Z", "published", True))

    def test_vanished_opportunity_is_kept_inactive(self):
        store.write_ccfddl(self.conn, [], self.confs, self.opps, [], [], "v1")
        store.write_ccfddl(self.conn, [], self.confs, self.opps[:1], [], [], "v2")
        rows = dict(self.conn.execute("SELECT id, active FROM opportunity").fetchall())
        self.assertEqual(rows, {"AI/testc/2027#0": 1, "AI/testc/2027#1": 0})

    def test_unknown_effective_reason(self):
        store.write_ccfddl(self.conn, [], self.confs, self.opps, [], [], "v1")
        row = self.conn.execute("SELECT * FROM date_field WHERE opportunity_id='AI/testc/2027#1' "
                                "AND kind='full'").fetchone()
        self.assertEqual(library.effective(row), {"v": None, "p": None, "s": "unknown", "m": False, "r": "tbd"})


class AbstractPolicyTests(unittest.TestCase):
    """CCFDDL lists only abstract deadlines that exist: absent means 'no separate abstract'."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = store.connect(Path(self.tmp.name))
        yaml_text = CONF_YAML + """    - year: 2028
      id: testc28
      timeline:
        - abstract_deadline: TBD
          deadline: '2027-11-08 23:59:59'
      timezone: AoE
"""
        files = ccfddl.read_archive(make_archive({"conference/AI/testc.yml": yaml_text}))
        confs, opps, _ = ccfddl.parse_conferences(files)
        store.write_ccfddl(self.conn, [], confs, opps, [], [], "v1")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _row(self, opp_id, kind="abstract"):
        return self.conn.execute("SELECT * FROM date_field WHERE opportunity_id=? AND kind=?",
                                 (opp_id, kind)).fetchone()

    def test_absent_abstract_means_none(self):
        eff = library.effective(self._row("AI/testc/2027#1"))
        self.assertEqual((eff["v"], eff["s"], eff["r"]), (None, "none", "assumed_no_abstract"))

    def test_tbd_abstract_stays_unknown(self):
        eff = library.effective(self._row("AI/testc/2028#0"))
        self.assertEqual((eff["s"], eff["r"]), ("unknown", "tbd"))

    def test_published_abstract_unaffected(self):
        self.assertEqual(library.effective(self._row("AI/testc/2027#0"))["s"], "published")

    def test_absent_other_kinds_stay_unknown(self):
        eff = library.effective(self._row("AI/testc/2027#1", "notification"))
        self.assertEqual((eff["s"], eff["r"]), ("unknown", "missing"))

    def test_manual_abstract_overrides_assumption(self):
        with self.conn:
            self.conn.execute("UPDATE date_field SET manual_utc='2026-12-01T00:00:00Z' "
                              "WHERE opportunity_id='AI/testc/2027#1' AND kind='abstract'")
        eff = library.effective(self._row("AI/testc/2027#1"))
        self.assertEqual((eff["v"], eff["m"]), ("2026-12-01T00:00:00Z", True))


class OpenAcceptTests(unittest.TestCase):
    def test_parse_tracks(self):
        page = (FIXTURES / "openaccept_kdd.html").read_text(encoding="utf-8")
        parsed = openaccept.parse_page(page, "https://openaccept.org/c/dm/kdd/")
        self.assertEqual(parsed["abbr"], "KDD")
        self.assertEqual([t["track"] for t in parsed["tracks"]], ["Main Track", "Applied Data Science"])
        top = parsed["tracks"][0]["rows"][0]
        self.assertEqual((top["year"], top["submitted"], top["accepted"]), (2025, 2955, 552))
        self.assertAlmostEqual(top["rate"], 0.1868)
        self.assertEqual(top["url"], "https://openaccept.org/c/dm/kdd/2025/")

    def test_matching_requires_explicit_identity(self):
        confs = [{"key": "SE/fse", "title": "FSE"}, {"key": "SC/fse", "title": "FSE"},
                 {"key": "AI/aaai", "title": "AAAI"}, {"key": "DB/pakdd", "title": "PAKDD"}]
        self.assertEqual(openaccept.match_conference("aaai", "AAAI", confs), ("AI/aaai", "title"))
        self.assertEqual(openaccept.match_conference("fse-esec", "FSE", confs), ("SE/fse", "alias"))
        key, how = openaccept.match_conference("fse", "FSE", confs[:2])
        self.assertIsNone(key)
        self.assertTrue(how.startswith("ambiguous"))
        # similar names alone never match
        self.assertEqual(openaccept.match_conference("akdd", "AKDD", confs)[0], None)


if __name__ == "__main__":
    unittest.main()
