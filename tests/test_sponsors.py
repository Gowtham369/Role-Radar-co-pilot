"""Tests for sponsors.py: name matching, tiers, posting language, and an index scan."""
import gzip
import json
import tempfile
import unittest
from pathlib import Path

import sponsors


class Matching(unittest.TestCase):
    def test_tokens_fold_initialisms_and_suffixes(self):
        self.assertEqual(sponsors.tokens("I.B.M. Corporation"), ["ibm", "corp"])
        self.assertEqual(sponsors.tokens("The Walt Disney Company"), ["walt", "disney", "co"])

    def test_plausible_is_a_token_prefix(self):
        t = sponsors.tokens
        self.assertTrue(sponsors.plausible(t("Notion"), t("Notion Labs, Inc.")))
        self.assertFalse(sponsors.plausible(t("Meta"), t("Metabolic Inc")))

    def test_strict_allows_only_legal_forms(self):
        t = sponsors.tokens
        self.assertTrue(sponsors.strict(t("Coinbase"), t("Coinbase, Inc.")))
        self.assertFalse(sponsors.strict(t("GitLab"), t("GitLab Foundation")))


class Tiers(unittest.TestCase):
    base = {"lcas": 50, "pwd": 5, "perm": 5, "does_gc": True, "last_year": 2026,
            "staffing_share": 0.05, "staffing_shop": False}

    def tier(self, **changes):
        return sponsors.classify(dict(self.base, **changes), year=2026)

    def test_tiers(self):
        self.assertEqual(self.tier(), "strong")
        self.assertEqual(self.tier(does_gc=False, pwd=0, perm=0), "moderate")
        self.assertEqual(self.tier(last_year=2021), "weak")
        self.assertEqual(self.tier(lcas=2, pwd=0, perm=0), "weak")
        self.assertEqual(self.tier(staffing_shop=True), "staffing-shop")
        self.assertEqual(self.tier(lcas=0, pwd=0, perm=0), "none")
        self.assertEqual(sponsors.classify(None), "unknown")


class PostingStance(unittest.TestCase):
    def test_refusals_win_over_offer_words(self):
        self.assertEqual(sponsors.posting_stance(
            "We are unable to offer visa sponsorship for this role."), "refuses")
        self.assertEqual(sponsors.posting_stance(
            "Candidates must be authorized to work without requiring sponsorship."), "refuses")
        self.assertEqual(sponsors.posting_stance("We don’t sponsor visas."), "refuses")

    def test_citizenship_and_offers(self):
        self.assertEqual(sponsors.posting_stance("Must be a U.S. citizen with TS/SCI."), "citizens_only")
        self.assertEqual(sponsors.posting_stance("Visa sponsorship is available."), "offers")
        self.assertEqual(sponsors.posting_stance("Build great infrastructure."), "")
        self.assertEqual(sponsors.posting_stance(""), "")


class IndexScan(unittest.TestCase):
    def test_exact_band_beats_a_busier_loose_match(self):
        rows = [
            {"k": "1", "n": "Coinbase", "filed": 2, "ly": 2026},
            {"k": "2", "n": "Coinbase, Inc.", "filed": 900, "pwd": 100, "perm": 50, "gc": True,
             "ly": 2026, "sh": 0.01},
            {"k": "3", "n": "Harvey Nash Inc.", "filed": 400, "ly": 2026, "sv": True},
            {"k": "4", "n": "Harvey AI Corporation", "filed": 80, "ly": 2026},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "index.ndjson.gz"
            with gzip.open(path, "wt", encoding="utf-8") as fh:
                for r in rows:
                    fh.write(json.dumps(r) + "\n")
                fh.write("not json\n")
            found = sponsors._scan(["Coinbase", "Harvey AI", "Unknown Co"], path)
        self.assertEqual(found["Coinbase"][0]["n"], "Coinbase, Inc.")
        self.assertEqual(found["Coinbase"][1], "exact")
        self.assertEqual(found["Harvey AI"][0]["n"], "Harvey AI Corporation")
        self.assertEqual(found["Unknown Co"], (None, None))


if __name__ == "__main__":
    unittest.main()
