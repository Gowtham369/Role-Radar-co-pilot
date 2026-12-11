"""Tests for tailor.py (AI ranking + tailored resumes). No network: the API call
is replaced with a fake, and PDF rendering is stubbed."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import agent
import server
import tailor

MASTER = """Jane Doe
Senior DevOps Engineer, Brooksource, Dallas TX, 2021 - Present
- Cut AWS spend by $6K/month by rightsizing EKS node groups with Karpenter
- Built GitHub Actions and ArgoCD pipelines for 40 services
DevOps Engineer, Acme Corp, Austin TX, 2018 - 2021
- Ran Terraform for 3 AWS accounts
Education: B.Tech in Computer Science, JNTU, 2017
Certifications: AWS Certified Solutions Architect Associate, Certified Kubernetes Administrator"""

PROFILE = {"first_name": "Jane", "last_name": "Doe", "email": "jane@example.com",
           "master_resume": MASTER, "skills": "Kubernetes, Terraform, AWS"}

LONG_POSTING = ("We need a Senior DevOps Engineer to run Kubernetes on AWS with Terraform, "
                "Argo CD and GitHub Actions. 5+ years experience. ") * 8

JOB = {"title": "Senior DevOps Engineer", "company": "Initech", "location": "Dallas, TX",
       "url": "https://jobs.example.com/1", "summary": "short", "description": LONG_POSTING,
       "tech": ["Kubernetes", "Terraform", "AWS", "Datadog"]}


def resp(payload, stop="end_turn"):
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=json.dumps(payload))], stop_reason=stop,
        usage=SimpleNamespace(input_tokens=1000, output_tokens=500,
                              cache_read_input_tokens=0, cache_creation_input_tokens=0))


DRAFT = {
    "requirements": [{"requirement": "Kubernetes", "status": "matched", "evidence": "EKS at Brooksource"},
                     {"requirement": "Datadog", "status": "gap", "evidence": ""}],
    "resume": {
        "headline": "Senior DevOps Engineer for AWS and Kubernetes platforms",
        "summary": "DevOps engineer who cut AWS spend by $6K per month. Led a team of 25 engineers.",
        "skills": [{"group": "Cloud", "items": ["AWS", "Kubernetes", "Terraform"]}],
        "experience": [
            {"title": "Senior DevOps Engineer", "company": "Brooksource", "location": "Dallas TX",
             "dates": "2021 - Present",
             "bullets": ["Cut AWS spend by $6,000/month by rightsizing EKS node groups",
                         "Built GitHub Actions and ArgoCD pipelines for 40 services",
                         "Improved uptime to 99.99% across all regions"]},
            {"title": "Platform Lead", "company": "Globex", "location": "Remote", "dates": "2016 - 2018",
             "bullets": ["Ran everything"]},
        ],
        "education": ["B.Tech in Computer Science, JNTU, 2017", "MBA, Harvard Business School"],
        "certifications": ["Certified Kubernetes Administrator", "Google Professional Cloud Architect"],
    },
    "cover_letter": {"greeting": "Dear Hiring Manager,",
                     "paragraphs": ["I run Kubernetes on AWS every day.",
                                    "I saved $6K a month on EKS. I also saved $2M on licences."],
                     "closing": "Thank you,"},
}

REVIEW = {"edits": [{"doc": "resume", "old": "Senior DevOps Engineer for AWS and Kubernetes platforms",
                     "new": "Senior DevOps Engineer: AWS, Kubernetes, Terraform", "reason": "keywords"},
                    {"doc": "resume", "old": "text that is not there", "new": "x", "reason": "stale"}],
          "grounding_issues": ["Globex isn't in the master resume"], "overall": "Strong fit."}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.patches = [
            mock.patch.object(tailor, "RANKS_FILE", d / "ranks.json"),
            mock.patch.object(tailor, "TAILORED_DIR", d / "tailored"),
            mock.patch.object(agent, "USAGE_FILE", d / "usage.json"),
            mock.patch.object(agent, "available", lambda: True),
            mock.patch.object(agent, "_alert", lambda spent: None),
            mock.patch.object(tailor, "render_pdf", self.fake_pdf),
        ]
        for p in self.patches:
            p.start()
        self.calls = []

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    @staticmethod
    def fake_pdf(html_text, path):
        Path(path).write_bytes(b"%PDF-1.4 fake")
        return True


class FactCheck(unittest.TestCase):
    def test_numbers_normalise(self):
        self.assertEqual(tailor.numbers_in("saved $6K/month"), tailor.numbers_in("saved $6,000 a month"))
        self.assertIn(40, tailor.numbers_in("for 40 services"))
        self.assertIn(99.99, tailor.numbers_in("99.99% uptime"))

    def test_removes_ungrounded_claims(self):
        docs = json.loads(json.dumps({"resume": DRAFT["resume"], "cover_letter": DRAFT["cover_letter"]}))
        docs, warnings = tailor.fact_check(docs, tailor.source_text(PROFILE))
        r = docs["resume"]
        bullets = r["experience"][0]["bullets"]
        self.assertEqual(len(bullets), 2)                       # 99.99% bullet dropped
        self.assertTrue(any("6,000" in b for b in bullets))     # $6K kept as $6,000
        self.assertEqual([x["company"] for x in r["experience"]], ["Brooksource"])  # Globex dropped
        self.assertNotIn("25 engineers", r["summary"])
        self.assertIn("$6K", r["summary"])
        self.assertEqual(r["education"], ["B.Tech in Computer Science, JNTU, 2017"])
        self.assertEqual(r["certifications"], ["Certified Kubernetes Administrator"])
        self.assertEqual(docs["cover_letter"]["paragraphs"],
                         ["I run Kubernetes on AWS every day.", "I saved $6K a month on EKS."])
        self.assertTrue(any("Globex" in w for w in warnings))
        self.assertTrue(any("2M" in w or "2000000" in w for w in warnings))

    def test_apply_edits(self):
        docs = json.loads(json.dumps({"resume": DRAFT["resume"], "cover_letter": DRAFT["cover_letter"]}))
        docs, applied, skipped = tailor.apply_edits(docs, REVIEW["edits"])
        self.assertEqual(docs["resume"]["headline"], "Senior DevOps Engineer: AWS, Kubernetes, Terraform")
        self.assertEqual((len(applied), len(skipped)), (1, 1))

    def test_empty_edit_deletes_bullet(self):
        docs = json.loads(json.dumps({"resume": DRAFT["resume"], "cover_letter": DRAFT["cover_letter"]}))
        docs, applied, _ = tailor.apply_edits(
            docs, [{"doc": "resume", "old": "Ran everything", "new": "", "reason": "vague"}])
        self.assertEqual(docs["resume"]["experience"][1]["bullets"], [])


class Ranking(Base):
    def fake_rank(self, **kw):
        self.calls.append(kw)
        ids = [line.split('"')[1] for line in kw["messages"][0]["content"].splitlines()
               if line.startswith("<posting id=")]
        return resp({"jobs": [{"id": i, "technical": 90, "experience": 80, "career": 150,
                               "strengths": ["EKS"], "gaps": ["Datadog"]} for i in ids]})

    def test_rank_caches_until_profile_changes(self):
        jobs = [dict(JOB, url=f"https://jobs.example.com/{n}") for n in range(3)]
        with mock.patch.object(tailor, "_create", self.fake_rank):
            r = tailor.rank_jobs(jobs, PROFILE)
            self.assertEqual(r["ranked"], 3)
            self.assertEqual(len(self.calls), 1)
            self.assertEqual(self.calls[0]["model"], agent.MODEL)
            self.assertEqual(self.calls[0]["thinking"], {"type": "disabled"})
            rank = tailor.ranks_for(jobs, PROFILE)[jobs[0]["url"]]
            self.assertEqual(rank["scores"]["career"], 100)                # clamped
            self.assertEqual(rank["score"], round(90 * .35 + 80 * .30 + 100 * .35))
            self.assertEqual(tailor.rank_jobs(jobs, PROFILE)["ranked"], 0)  # cached
            self.assertEqual(len(self.calls), 1)
            changed = dict(PROFILE, master_resume=MASTER + "\nNew role")
            self.assertEqual(tailor.ranks_for(jobs, changed), {})
            self.assertEqual(tailor.rank_jobs(jobs, changed)["ranked"], 3)
        self.assertGreater(agent.budget_status()["spent"], 0)

    def test_stops_when_budget_is_spent(self):
        with mock.patch.object(agent, "BUDGET_USD", 0.0), \
                mock.patch.object(tailor, "_create", self.fake_rank):
            r = tailor.rank_jobs([JOB], PROFILE)
        self.assertEqual(r["ranked"], 0)
        self.assertIn("budget", r["error"])
        self.assertEqual(self.calls, [])

    def test_needs_resume_text(self):
        self.assertIn("Profile", tailor.rank_jobs([JOB], {})["error"])

    def test_refusal_is_reported(self):
        with mock.patch.object(tailor, "_create", lambda **kw: resp({}, stop="refusal")):
            self.assertIn("declined", tailor.rank_jobs([JOB], PROFILE)["error"])


class Tailoring(Base):
    def fake_tailor(self, **kw):
        self.calls.append(kw)
        return resp(DRAFT if len(self.calls) == 1 else REVIEW)

    def test_end_to_end(self):
        with mock.patch.object(tailor, "_create", self.fake_tailor):
            meta = tailor.tailor(JOB, PROFILE)
        self.assertNotIn("error", meta)
        self.assertEqual(len(self.calls), 2)                      # draft + review
        self.assertEqual(self.calls[0]["thinking"], {"type": "adaptive"})
        self.assertIn("<posting>", self.calls[0]["messages"][0]["content"])
        self.assertIn(MASTER, self.calls[0]["system"][0]["text"])
        out = tailor.TAILORED_DIR / tailor.job_key(JOB["url"])
        for name in ("resume.pdf", "resume.html", "resume.txt", "cover_letter.txt", "meta.json"):
            self.assertTrue((out / name).is_file(), name)
        text = (out / "resume.txt").read_text()
        self.assertIn("jane@example.com", text)                   # contact from profile
        self.assertIn("Senior DevOps Engineer: AWS, Kubernetes, Terraform", text)  # review edit
        self.assertNotIn("Globex", text)
        self.assertNotIn("99.99", text)
        self.assertEqual(meta["review"]["edits_applied"], 1)
        self.assertIn({"keyword": "Datadog", "status": "gap"}, meta["keywords"])
        self.assertTrue(meta["warnings"])
        self.assertEqual(tailor.tailored_file(JOB["url"], "resume.pdf"), out / "resume.pdf")
        self.assertIsNone(tailor.tailored_file(JOB["url"], "../meta.json"))

    def test_html_is_escaped(self):
        bad = json.loads(json.dumps(DRAFT["resume"]))
        bad["headline"] = "<script>alert(1)</script>"
        self.assertNotIn("<script>alert", tailor.resume_html(bad, PROFILE))

    def test_short_posting_asks_for_full_text(self):
        with mock.patch.object(tailor, "_create", self.fake_tailor):
            meta = tailor.tailor(dict(JOB, description="short"), PROFILE)
        self.assertEqual(meta["error"], "need_posting")
        self.assertEqual(self.calls, [])

    def test_no_pdf_falls_back_to_html(self):
        with mock.patch.object(tailor, "_create", self.fake_tailor), \
                mock.patch.object(tailor, "render_pdf", lambda h, p: False):
            meta = tailor.tailor(JOB, PROFILE)
        self.assertEqual(meta["files"]["resume"], "resume.html")
        self.assertTrue(any("PDF" in w for w in meta["warnings"]))


class ServerWiring(Base):
    def test_jobs_api_strips_description_and_sorts_by_ai(self):
        jobs = [dict(JOB, url="https://jobs.example.com/a"), dict(JOB, url="https://jobs.example.com/b")]
        ranks = {tailor.job_key(jobs[1]["url"]): {"score": 88, "verdict": "strong", "fingerprint":
                                                  tailor.fingerprint(PROFILE), "scores": {}}}
        tailor.storage.write_json(tailor.RANKS_FILE, ranks)
        with mock.patch.object(server.filters, "strict_enabled", lambda p: False):
            res = server.query_jobs({"jobs": jobs}, {"sort": ["ai"]}, PROFILE)
        self.assertEqual([j["url"][-1] for j in res["jobs"]], ["b", "a"])
        self.assertTrue(all("description" not in j for j in res["jobs"]))
        self.assertEqual(res["jobs"][0]["ai"]["score"], 88)
        self.assertNotIn("fingerprint", res["jobs"][0]["ai"])

    def test_apply_command_passes_tailored_files(self):
        cmd = server.apply_command("https://x.io/1", "T", "C", False,
                                   resume="/r/resume.pdf", cover_letter="/r/cover_letter.txt")
        self.assertIn("--resume=/r/resume.pdf", cmd)
        self.assertIn("--cover-letter=/r/cover_letter.txt", cmd)
        self.assertEqual(cmd[-2:], ["--", "https://x.io/1"])


class ScraperKeepsPosting(unittest.TestCase):
    def test_greenhouse_description_stored(self):
        import scraper
        body = "<p>Run Kubernetes on AWS.</p>" * 600
        fake = {"jobs": [{"title": "Senior DevOps Engineer", "content": body, "location": {"name": "Dallas, TX"},
                          "absolute_url": "https://boards.greenhouse.io/x/jobs/1"}]}
        with mock.patch.object(scraper, "fetch_json", lambda url: fake):
            jobs = scraper.fetch_greenhouse({"name": "X", "slug": "x", "ats": "greenhouse"})
        self.assertEqual(len(jobs[0]["description"]), scraper.DESC_CHARS)
        self.assertTrue(jobs[0]["description"].startswith("Run Kubernetes on AWS."))


class Applier(unittest.TestCase):
    def test_overrides(self):
        import applier
        with tempfile.TemporaryDirectory() as d:
            r, c = Path(d, "resume.pdf"), Path(d, "cover_letter.txt")
            r.write_bytes(b"%PDF")
            c.write_text("Dear team,\n\nHello.\n")
            p = applier.with_overrides({"resume_path": "/old.pdf", "cover_letter": "old"}, str(r), str(c))
            self.assertEqual(p["resume_path"], str(r))
            self.assertEqual(p["cover_letter"], "Dear team,\n\nHello.")
            self.assertEqual(applier.with_overrides({"resume_path": "/old.pdf"}, "/missing.pdf")["resume_path"],
                             "/old.pdf")


if __name__ == "__main__":
    unittest.main()
