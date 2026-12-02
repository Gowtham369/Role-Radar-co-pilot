"""Tests for matching.py and the scraper's pure helpers."""
import unittest

import matching
import scraper


class Matching(unittest.TestCase):
    def test_parse_skills(self):
        self.assertEqual(matching.parse_skills("Python, k8s;\nPython , Go"), ["python", "k8s", "go"])
        self.assertEqual(matching.parse_skills(""), [])

    def test_score(self):
        job = {"title": "Senior Go Engineer", "summary": "Kubernetes and Terraform", "tech": ["aws"]}
        res = matching.score_job(job, ["go", "terraform", "rust", "aws"])
        self.assertEqual(res["matched"], 3)
        self.assertGreaterEqual(res["match_pct"], 75)
        self.assertIsNone(matching.score_job(job, [])["match_pct"])

    def test_whole_tokens_only(self):
        self.assertEqual(matching.score_job({"title": "Category lead", "summary": "goals"}, ["go"])["matched"], 0)


class ScraperHelpers(unittest.TestCase):
    def test_us_location(self):
        self.assertTrue(scraper.is_us_location("San Francisco, CA"))
        self.assertFalse(scraper.is_us_location("London, UK"))
        self.assertFalse(scraper.is_us_location(""))

    def test_web_url_and_slug(self):
        self.assertEqual(scraper.web_url("https://x.io/job/1"), "https://x.io/job/1")
        self.assertEqual(scraper.web_url("javascript:alert(1)"), "")
        self.assertEqual(scraper.slug({"slug": "../admin?x=1"}), "..%2Fadmin%3Fx%3D1")

    def test_categorize(self):
        self.assertEqual(scraper.categorize("Machine Learning Engineer"), "AI Engineer")
        self.assertIsNone(scraper.categorize("Account Executive"))


if __name__ == "__main__":
    unittest.main()
