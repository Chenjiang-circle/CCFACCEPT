"""The review-policy file must be well formed, and every verdict must be backed by a source."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import review  # noqa: E402


class ReviewPolicyTests(unittest.TestCase):
    def test_entries_are_valid_and_sourced(self):
        data = review.load()
        self.assertGreater(len(data), 0)
        for key, p in data.items():
            with self.subTest(key=key):
                self.assertIn(p["mode"], review.MODES)
                self.assertIn(p.get("blind"), review.BLIND)
                for e in p["evidence"]:
                    self.assertTrue(e["quote"].strip())
                    self.assertRegex(e["url"], r"^https?://")
                if p["mode"] != "unknown" or p.get("blind"):
                    self.assertTrue(p["evidence"])

    def test_brief_defaults_to_unknown(self):
        self.assertEqual(review.brief("no/such"), {"mode": "unknown", "blind": None})
        self.assertIsNone(review.policy("no/such"))

    def test_missing_broken_and_edited_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "p.json"
            self.assertEqual(review.load(f), {})
            f.write_text("{oops")
            self.assertEqual(review.load(f), {})
            f.write_text(json.dumps({"conferences": {"a": {"mode": "invited"}}}))
            self.assertEqual(review.load(f)["a"]["mode"], "invited")
            f.write_text(json.dumps({"conferences": {"a": {"mode": "reciprocal"}}}))
            self.assertEqual(review.load(f)["a"]["mode"], "reciprocal")


if __name__ == "__main__":
    unittest.main()
