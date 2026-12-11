"""Tests for server.py: job queries, apply argv, and the HTTP security layer."""
import http.client
import threading
import unittest
from http.server import ThreadingHTTPServer

import server


def job(**kw):
    base = {"title": "SRE", "company": "Acme", "category": "Site Reliability Engineer",
            "location": "Austin, TX", "summary": "", "url": "https://x.io/1", "is_us": True}
    base.update(kw)
    return base


class QueryJobs(unittest.TestCase):
    data = {"last_updated": None, "jobs": [
        job(url="https://x.io/1", visa="refuses"),
        job(url="https://x.io/2", sponsor={"tier": "strong"}),
        job(url="https://x.io/3", sponsor={"tier": "weak"}),
        job(url="https://x.io/4", visa="offers", sponsor={"tier": "unknown"}),
    ]}

    def urls(self, result):
        return [j["url"][-1] for j in result["jobs"]]

    def test_hides_refusals_only_when_profile_needs_sponsorship(self):
        self.assertEqual(server.query_jobs(self.data, {}, {})["count"], 4)
        res = server.query_jobs(self.data, {}, {"require_sponsorship": "Yes"})
        self.assertEqual(self.urls(res), ["2", "3", "4"])
        self.assertEqual(res["hidden_no_sponsorship"], 1)

    def test_sponsor_filter(self):
        res = server.query_jobs(self.data, {"sponsor": ["1"]}, {})
        self.assertEqual(self.urls(res), ["2", "4"])


class ApplyCommand(unittest.TestCase):
    def test_values_cannot_become_flags(self):
        cmd = server.apply_command("https://x.io/1", "--submit", "-c", False)
        self.assertIn("--title=--submit", cmd)
        self.assertEqual(cmd[-2:], ["--", "https://x.io/1"])
        self.assertIn("--no-submit", cmd)

    def test_valid_job_url(self):
        self.assertTrue(server.valid_job_url("https://boards.greenhouse.io/x/jobs/1"))
        self.assertFalse(server.valid_job_url("http://x.io"))
        self.assertFalse(server.valid_job_url("https://user@x.io"))
        self.assertFalse(server.valid_job_url("file:///etc/passwd"))


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.token = server.SESSIONS.create()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def request(self, method, path, body=None, headers=None, authed=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = dict(headers or {})
        if authed:
            h["Cookie"] = f"session={self.token}"
        conn.request(method, path, body=body, headers=h)
        resp = conn.getresponse()
        resp.read()
        conn.close()
        return resp

    def test_unauthenticated(self):
        self.assertEqual(self.request("GET", "/dashboard", authed=False).status, 302)
        self.assertEqual(self.request("GET", "/api/jobs", authed=False).status, 401)

    def test_security_headers(self):
        resp = self.request("GET", "/login", authed=False)
        self.assertEqual(resp.getheader("X-Frame-Options"), "DENY")
        self.assertIn("frame-ancestors 'none'", resp.getheader("Content-Security-Policy"))

    def test_cross_site_post_refused(self):
        resp = self.request("POST", "/api/tracker", body="{}",
                            headers={"Origin": "https://evil.example", "Content-Type": "application/json"})
        self.assertEqual(resp.status, 403)

    def test_bad_bodies(self):
        self.assertEqual(self.request("POST", "/api/tracker", body="not json").status, 400)
        self.assertEqual(self.request("POST", "/api/apply", body='{"url": "javascript:x"}').status, 400)
        big = {"Content-Length": str(server.MAX_BODY + 1)}
        self.assertEqual(self.request("POST", "/api/tracker", headers=big).status, 400)

    def test_tailored_file_rejects_bad_requests(self):
        bad = ["key=../../etc&name=resume.pdf", "key=0123456789abcdef&name=meta.json",
               "key=0123456789abcdef&name=../profile.json", "key=ZZZZ&name=resume.pdf"]
        for q in bad:
            self.assertEqual(self.request("GET", "/api/tailored/file?" + q).status, 400, q)
        self.assertEqual(self.request("GET", "/api/tailored/file?key=0123456789abcdef&name=resume.pdf").status, 404)
        self.assertEqual(self.request("POST", "/api/rank", body='{"urls": "x"}').status, 400)
        self.assertEqual(self.request("POST", "/api/tailor", body='{"url": "https://nope.example/1"}').status, 400)

    def test_static_traversal(self):
        self.assertIn(self.request("GET", "/static/../server.py").status, (403, 404))
        self.assertEqual(self.request("GET", "/static/app.js").status, 200)


if __name__ == "__main__":
    unittest.main()
