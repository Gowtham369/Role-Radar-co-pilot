"""Tests for filters.py: the strict job filters."""
import unittest

import filters


def job(title="DevOps Engineer", text=""):
    return dict({"title": title}, **filters.scan_posting(title, text))


class Years(unittest.TestCase):
    def test_reads_floors(self):
        self.assertEqual(filters.years_required("5+ years of experience with AWS"), 5)
        self.assertEqual(filters.years_required("Minimum of 10 years experience"), 10)
        self.assertEqual(filters.years_required("7-10 years of hands-on experience"), 7)
        self.assertEqual(filters.years_required("ten years of professional experience"), 10)
        self.assertIsNone(filters.years_required("We were founded 20 years ago."))

    def test_smallest_floor_wins(self):
        text = "3+ years of experience with Terraform. 10+ years of experience is a plus."
        self.assertEqual(filters.years_required(text), 3)


class Reasons(unittest.TestCase):
    def test_keeps_a_good_fit(self):
        self.assertEqual(filters.reasons(job("Senior DevOps Engineer", "5+ years of experience"), {}), [])

    def test_seniority_titles(self):
        self.assertIn("title: staff", filters.reasons(job("Staff Site Reliability Engineer"), {}))
        self.assertIn("title: lead", filters.reasons(job("Lead Platform Engineer"), {}))
        # "leader" or "leading" in a title is not the word "lead"
        self.assertEqual(filters.reasons(job("Cloud Engineer, Leadership Tools"), {}), [])

    def test_custom_title_words(self):
        profile = {"exclude_title_words": "principal"}
        self.assertEqual(filters.reasons(job("Lead SRE"), profile), [])
        self.assertTrue(filters.reasons(job("Principal SRE"), profile))

    def test_years_clearance_contract_support(self):
        self.assertIn("asks 10+ years", filters.reasons(job(text="10+ years of experience"), {}))
        self.assertEqual(filters.reasons(job(text="10+ years of experience"),
                                         {"max_years_required": "12"}), [])
        self.assertIn("clearance / citizenship",
                      filters.reasons(job(text="Must hold an active Secret clearance."), {}))
        self.assertIn("contract", filters.reasons(job("DevOps Engineer (Contract)"), {}))
        self.assertIn("internship", filters.reasons(job("Cloud Engineering Intern"), {}))
        self.assertIn("support / admin role", filters.reasons(job("Technical Support Engineer"), {}))

    def test_contract_management_is_not_a_contract_role(self):
        self.assertNotIn("contract", filters.reasons(
            job("Cloud Engineer", "You will help with contract management tooling."), {}))

    def test_switch(self):
        self.assertTrue(filters.strict_enabled({}))
        self.assertFalse(filters.strict_enabled({"strict_filters": False}))
        self.assertFalse(filters.strict_enabled({"strict_filters": "off"}))


if __name__ == "__main__":
    unittest.main()
