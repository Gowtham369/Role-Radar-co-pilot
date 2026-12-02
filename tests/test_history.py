"""Tests for history.py: importing past applications and the per-company limits."""
import csv
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import history


class Keys(unittest.TestCase):
    def test_company_key(self):
        self.assertEqual(history.company_key("Datadog, Inc."), history.company_key("datadog"))
        self.assertEqual(history.company_key("The Walt Disney Company"), "waltdisney")

    def test_url_key(self):
        a = "https://jobs.ashbyhq.com/acme/123/application?utm=x"
        self.assertEqual(history.url_key(a), history.url_key("https://jobs.ashbyhq.com/acme/123"))


class ImportTsenta(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.apps = self.dir / "apps.csv"
        self.tracker = self.dir / "tracker.csv"
        with open(self.apps, "w", newline="") as fh:
            w = csv.DictWriter(fh, ["applicationId", "companyName", "jobTitle", "url", "createdAt", "status"])
            w.writeheader()
            w.writerow({"applicationId": "a1", "companyName": "Acme, Inc.", "jobTitle": "SRE",
                        "url": "https://x.io/1", "createdAt": "2026-12-01T10:00:00Z", "status": "COMPLETED"})
            w.writerow({"applicationId": "a2", "companyName": "Acme", "jobTitle": "DevOps Engineer",
                        "url": "https://x.io/2", "createdAt": "2026-11-29T10:00:00Z", "status": "COMPLETED"})
            w.writerow({"applicationId": "a3", "companyName": "Beta", "jobTitle": "Cloud Engineer",
                        "url": "https://x.io/3", "createdAt": "2026-12-01T10:00:00Z", "status": "SKIPPED"})
        with open(self.tracker, "w", newline="") as fh:
            w = csv.DictWriter(fh, ["applicationId", "companyName", "positionTitle", "status"])
            w.writeheader()
            w.writerow({"applicationId": "a2", "companyName": "Acme", "positionTitle": "DevOps Engineer",
                        "status": "REJECTED"})

    def test_only_sent_applications_with_outcomes(self):
        entries = history.parse_tsenta(self.apps, self.tracker)
        self.assertEqual([e["id"] for e in entries], ["a1", "a2"])
        self.assertEqual(entries[1]["outcome"], "REJECTED")

    def test_reimport_replaces(self):
        with mock.patch.object(history, "HISTORY_FILE", self.dir / "history.json"):
            history.save_entries(history.parse_tsenta(self.apps), "tsenta")
            data = history.save_entries(history.parse_tsenta(self.apps), "tsenta")
            self.assertEqual(len(data["entries"]), 2)

    def test_index_applied_and_caps(self):
        now = datetime(2026, 12, 2, tzinfo=timezone.utc)
        idx = history.Index(history.parse_tsenta(self.apps), now=now)
        self.assertTrue(idx.applied({"url": "https://x.io/1?ref=feed"}))
        self.assertTrue(idx.applied({"company": "ACME LLC", "title": "sre", "url": "https://y.io/9"}))
        self.assertFalse(idx.applied({"company": "Acme", "title": "Platform Engineer"}))
        self.assertIn("7 days", idx.cap_reason("Acme", {}))
        self.assertEqual(idx.cap_reason("Acme", {"company_cap_7d": "3"}), "")
        self.assertEqual(idx.cap_reason("Beta", {}), "")

    def test_stats(self):
        rows = history.stats(history.parse_tsenta(self.apps, self.tracker))
        by = {r["family"]: r for r in rows}
        self.assertEqual(by["DevOps Engineer"]["rejected"], 1)
        self.assertEqual(by["Site Reliability Engineer"]["sent"], 1)


if __name__ == "__main__":
    unittest.main()
