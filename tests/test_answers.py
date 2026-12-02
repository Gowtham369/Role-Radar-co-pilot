"""Tests for answers.py: the saved answer bank."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import answers


class Bank(unittest.TestCase):
    def setUp(self):
        self.patch = mock.patch.object(answers, "ANSWERS_FILE",
                                       Path(tempfile.mkdtemp()) / "answers.json")
        self.patch.start()
        answers.save("What is your expected salary?", "130000-250000")
        answers.save("In what countries do you have the unrestricted right to work?",
                     "United States and India")
        answers.save("Do you have relatives working at this company?", "No")

    def tearDown(self):
        self.patch.stop()

    def test_exact_match_ignores_punctuation_and_required(self):
        hit = answers.lookup("What is your expected salary? *")
        self.assertEqual(hit["answer"], "130000-250000")
        self.assertTrue(hit["exact"])

    def test_close_match_is_flagged(self):
        hit = answers.lookup("In which countries do you have unrestricted right to work")
        self.assertEqual(hit["answer"], "United States and India")
        self.assertFalse(hit["exact"])

    def test_unrelated_question_gets_nothing(self):
        self.assertIsNone(answers.lookup("Why do you want to work here?"))

    def test_select_picks_matching_option(self):
        hit = answers.lookup("Do you have relatives working at this company?",
                             options=["Select...", "Yes", "No, I do not"])
        self.assertEqual(hit["answer"], "No, I do not")
        self.assertIsNone(answers.lookup("What is your expected salary?",
                                         options=["Under $100k", "$100k+"]))

    def test_replace_and_remove(self):
        answers.save("what is your EXPECTED salary", "140000")
        self.assertEqual(answers.lookup("What is your expected salary?")["answer"], "140000")
        self.assertEqual(len(answers.load()), 3)
        answers.remove("What is your expected salary?")
        self.assertIsNone(answers.lookup("What is your expected salary?"))


if __name__ == "__main__":
    unittest.main()
