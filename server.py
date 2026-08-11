"""Job dashboard web server — stdlib only.

Routes:
  /login            sign-in page (credentials in auth.json — change via set_password.py)
  /dashboard        US-focused dashboard (default view)
  /new_positions    explore roles across any locations (multi-select)
  /recent           roles grouped by posting age
  /api/jobs         job data as JSON
  /api/meta         locations, categories, companies, last-updated
  /api/refresh      POST — re-run the scraper

Run:  python3 server.py   (serves on http://127.0.0.1:8765 — this machine only)
"""
import hashlib
import json
import os
import secrets
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from zoneinfo import ZoneInfo

import agent
import matching
import scraper

BASE = Path(__file__).resolve().parent
STATIC = BASE / "static"
DATA_FILE = BASE / "data" / "jobs.json"
PORT = 8765
# Loopback only. The dashboard serves your full profile (name, phone, email,
# resume path) behind a single password, so it must not be reachable from the LAN.
HOST = "127.0.0.1"


def load_env():
    """Load KEY=VALUE lines from a local .env into the environment (without
    overwriting anything already set). Keeps secrets out of shell history; the
    file is git-ignored and never web-served, and the applier subprocess inherits
    these values. Called at import so both the server and the launched applier
    see e.g. ANTHROPIC_API_KEY."""
    env_file = BASE / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip().strip('"').strip("'")
        if key and val and key not in os.environ:
            os.environ[key] = val


load_env()

MIME = {".html": "text/html", ".css": "text/css", ".js": "application/javascript",
        ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png"}

_refresh_lock = threading.Lock()

AUTH_FILE = BASE / "auth.json"
PROFILE_FILE = BASE / "profile.json"
APPLICATIONS_FILE = BASE / "data" / "applications.json"
TRACKER_FILE = BASE / "data" / "tracker.json"
SESSIONS = set()

# Pipeline stages a tracked job can move through, in order.
STAGES = ["saved", "applied", "interviewing", "offer", "rejected"]


def load_tracker():
    if TRACKER_FILE.exists():
        return json.loads(TRACKER_FILE.read_text())
    return []


def save_tracker(items):
    TRACKER_FILE.parent.mkdir(exist_ok=True)
    TRACKER_FILE.write_text(json.dumps(items, indent=1))


def upsert_tracked(job, stage=None, notes=None):
    """Add a job to the pipeline or update it in place (keyed by URL)."""
    items = load_tracker()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if stage and stage not in STAGES:
        stage = None
    for it in items:
        if it.get("url") == job.get("url"):
            if stage:
                it["stage"] = stage
            if notes is not None:
                it["notes"] = notes
            for k in ("title", "company", "category"):
                if job.get(k):
                    it[k] = job[k]
            it["updated_at"] = now
            save_tracker(items)
            return it
    it = {
        "url": job.get("url", ""), "title": job.get("title", ""),
        "company": job.get("company", ""), "category": job.get("category", ""),
        "stage": stage or "saved", "notes": notes or "",
        "saved_at": now, "updated_at": now,
    }
    items.append(it)
    save_tracker(items)
    return it


def delete_tracked(url):
    items = [it for it in load_tracker() if it.get("url") != url]
    save_tracker(items)
    return items

PROFILE_KEYS = ["first_name", "last_name", "email", "phone", "location", "linkedin",
                "website", "resume_path", "cover_letter", "skills", "experience_summary",
                "work_authorized_us", "require_sponsorship", "auto_submit",
                "ai_answer_questions"]


def load_skills():
    try:
        profile = json.loads(PROFILE_FILE.read_text())
        return matching.parse_skills(profile.get("skills", ""))
    except Exception:
        return []


def check_login(username, password):
    auth = json.loads(AUTH_FILE.read_text())
    digest = hashlib.sha256((auth["salt"] + password).encode()).hexdigest()
    return (secrets.compare_digest(username, auth["username"])
            and secrets.compare_digest(digest, auth["hash"]))


# Auto-refresh schedule: 3 AM, 7 AM, 10 AM, 3 PM US Central time
CENTRAL = ZoneInfo("America/Chicago")
RUN_HOURS = (3, 7, 10, 15)
_next_run = None


def next_run_time():
    now = datetime.now(CENTRAL)
    slots = [datetime(now.year, now.month, now.day, h, tzinfo=CENTRAL) + timedelta(days=d)
             for d in (0, 1) for h in RUN_HOURS]
    return min(t for t in slots if t > now)


def scheduler_loop():
    global _next_run
    while True:
        _next_run = next_run_time()
        wait = (_next_run - datetime.now(CENTRAL)).total_seconds()
        time.sleep(max(wait, 1))
        if _refresh_lock.acquire(blocking=False):
            try:
                jobs, errors = scraper.scrape(verbose=False)
                print(f"[scheduler] {datetime.now(CENTRAL):%Y-%m-%d %H:%M %Z}: "
                      f"refreshed {len(jobs)} jobs ({len(errors)} boards failed)")
            except Exception as exc:
                print(f"[scheduler] refresh failed: {exc}")
            finally:
                _refresh_lock.release()


def load_data():
    if DATA_FILE.exists():
        return json.loads(DATA_FILE.read_text())
    return {"last_updated": None, "errors": [], "jobs": []}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, status, body, content_type="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path):
        if not path.is_file():
            return self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})
        self._send(HTTPStatus.OK, path.read_bytes(), MIME.get(path.suffix, "text/plain"))

    def _is_authed(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "session" and value in SESSIONS:
                return True
        return False

    def _redirect(self, location, cookie=None):
        self.send_response(HTTPStatus.FOUND)
        self.send_header("Location", location)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        route = parsed.path.rstrip("/") or "/"

        if route == "/login":
            return self._send_file(STATIC / "login.html")
        if not self._is_authed():
            if route.startswith("/api/"):
                return self._send(HTTPStatus.UNAUTHORIZED, {"error": "not signed in"})
            return self._redirect("/login")

        if route == "/":
            self.send_response(HTTPStatus.FOUND)
            self.send_header("Location", "/dashboard")
            self.end_headers()
        elif route == "/dashboard":
            self._send_file(STATIC / "dashboard.html")
        elif route == "/new_positions":
            self._send_file(STATIC / "new_positions.html")
        elif route == "/recent":
            self._send_file(STATIC / "recent.html")
        elif route == "/profile":
            self._send_file(STATIC / "profile.html")
        elif route == "/tracker":
            self._send_file(STATIC / "tracker.html")
        elif route == "/api/tracker":
            self._send(HTTPStatus.OK, {"stages": STAGES, "items": load_tracker()})
        elif route == "/api/agent_status":
            self._send(HTTPStatus.OK, agent.status())
        elif route == "/api/profile":
            self._send(HTTPStatus.OK, json.loads(PROFILE_FILE.read_text()))
        elif route == "/api/applications":
            apps = json.loads(APPLICATIONS_FILE.read_text()) if APPLICATIONS_FILE.exists() else []
            self._send(HTTPStatus.OK, list(reversed(apps))[:50])
        elif route.startswith("/static/"):
            target = (STATIC / route[len("/static/"):]).resolve()
            if STATIC.resolve() in target.parents or target == STATIC.resolve():
                self._send_file(target)
            else:
                self._send(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
        elif route == "/api/jobs":
            self._api_jobs(parse_qs(parsed.query))
        elif route == "/api/meta":
            self._api_meta()
        else:
            self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_POST(self):
        route = urlparse(self.path).path.rstrip("/")
        if route == "/login":
            length = int(self.headers.get("Content-Length") or 0)
            form = parse_qs(self.rfile.read(length).decode("utf-8"))
            user = form.get("username", [""])[0]
            pw = form.get("password", [""])[0]
            if check_login(user, pw):
                token = secrets.token_hex(32)
                SESSIONS.add(token)
                return self._redirect("/dashboard",
                                      cookie=f"session={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000")
            return self._redirect("/login?error=1")
        if not self._is_authed():
            return self._send(HTTPStatus.UNAUTHORIZED, {"error": "not signed in"})
        if route == "/api/profile":
            length = int(self.headers.get("Content-Length") or 0)
            incoming = json.loads(self.rfile.read(length).decode("utf-8"))
            profile = json.loads(PROFILE_FILE.read_text())
            for key in PROFILE_KEYS:
                if key in incoming:
                    profile[key] = incoming[key]
            PROFILE_FILE.write_text(json.dumps(profile, indent=1))
            return self._send(HTTPStatus.OK, {"status": "saved"})
        if route == "/api/draft_answer":
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            question = (body.get("question") or "").strip()
            if not question:
                return self._send(HTTPStatus.BAD_REQUEST, {"error": "empty question"})
            profile = json.loads(PROFILE_FILE.read_text())
            result = agent.answer_question(question, profile, kind="textarea")
            return self._send(HTTPStatus.OK, result)
        if route == "/api/tracker":
            length = int(self.headers.get("Content-Length") or 0)
            job = json.loads(self.rfile.read(length).decode("utf-8"))
            if not job.get("url"):
                return self._send(HTTPStatus.BAD_REQUEST, {"error": "missing url"})
            item = upsert_tracked(job, stage=job.get("stage"), notes=job.get("notes"))
            return self._send(HTTPStatus.OK, {"status": "ok", "item": item})
        if route == "/api/tracker/delete":
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            delete_tracked(body.get("url", ""))
            return self._send(HTTPStatus.OK, {"status": "removed"})
        if route == "/api/apply":
            length = int(self.headers.get("Content-Length") or 0)
            job = json.loads(self.rfile.read(length).decode("utf-8"))
            url = job.get("url", "")
            if not url.startswith("https://"):
                return self._send(HTTPStatus.BAD_REQUEST, {"error": "bad job url"})
            profile = json.loads(PROFILE_FILE.read_text())
            missing = [k for k in ("first_name", "last_name", "email") if not profile.get(k)]
            resume = profile.get("resume_path", "")
            if not resume or not Path(resume).expanduser().is_file():
                missing.append("resume_path (file not found)")
            if missing:
                return self._send(HTTPStatus.CONFLICT,
                                  {"error": "profile incomplete", "missing": missing})
            # Per-job override from the approval modal (True/False); falls back
            # to the profile default when the client doesn't send one.
            override = job.get("auto_submit")
            effective = override if isinstance(override, bool) else profile.get("auto_submit")
            cmd = [sys.executable, str(BASE / "applier.py"), url,
                   "--title", job.get("title", ""), "--company", job.get("company", ""),
                   "--submit" if effective else "--no-submit"]
            subprocess.Popen(cmd, cwd=str(BASE),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            # Launching an application moves the job into the "applied" column.
            upsert_tracked(job, stage="applied")
            return self._send(HTTPStatus.OK, {
                "status": "launched",
                "mode": ("auto-submit (holds for CAPTCHAs or AI-drafted answers)"
                         if effective else "fill, then leave open for your review"),
            })
        if route == "/api/refresh":
            if not _refresh_lock.acquire(blocking=False):
                return self._send(HTTPStatus.CONFLICT, {"status": "refresh already running"})
            try:
                jobs, errors = scraper.scrape(verbose=False)
                self._send(HTTPStatus.OK, {"status": "ok", "jobs": len(jobs), "errors": errors})
            except Exception as exc:
                self._send(HTTPStatus.INTERNAL_SERVER_ERROR, {"status": "error", "detail": str(exc)})
            finally:
                _refresh_lock.release()
        else:
            self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def _api_jobs(self, q):
        data = load_data()
        jobs = data["jobs"]
        if q.get("us_only", ["0"])[0] == "1":
            jobs = [j for j in jobs if j["is_us"]]
        cats = set(q.get("categories", [""])[0].split("|")) - {""}
        if cats:
            jobs = [j for j in jobs if j["category"] in cats]
        locs = set(q.get("locations", [""])[0].split("|")) - {""}
        if locs:
            jobs = [j for j in jobs if any(l.lower() in j["location"].lower() for l in locs)]
        # Visa filter. sponsorship=open drops postings that rule out sponsorship
        # or demand a clearance; sponsorship=offered keeps only explicit yeses.
        # Jobs scraped before this feature have no field — treat them as unknown.
        sponsorship = q.get("sponsorship", [""])[0]
        if sponsorship == "open":
            jobs = [j for j in jobs if j.get("sponsorship", "unknown") != "excluded"]
        elif sponsorship == "offered":
            jobs = [j for j in jobs if j.get("sponsorship") == "offered"]
        search = q.get("q", [""])[0].strip().lower()
        if search:
            jobs = [j for j in jobs
                    if search in j["title"].lower() or search in j["company"].lower()
                    or search in j["location"].lower() or search in j["summary"].lower()]

        # Annotate every job with a match score against the saved skills.
        skills = load_skills()
        jobs = [dict(j, **matching.score_job(j, skills)) for j in jobs]
        if skills and q.get("sort", [""])[0] == "match":
            jobs.sort(key=lambda j: (j.get("match_pct") or 0, j.get("posted_at") or ""),
                      reverse=True)

        self._send(HTTPStatus.OK, {
            "last_updated": data["last_updated"], "count": len(jobs),
            "has_skills": bool(skills), "jobs": jobs,
        })

    def _api_meta(self):
        data = load_data()
        locations, companies = {}, {}
        for j in data["jobs"]:
            for part in j["location"].split(";"):
                part = part.strip()
                if part:
                    locations[part] = locations.get(part, 0) + 1
            companies[j["company"]] = companies.get(j["company"], 0) + 1
        self._send(HTTPStatus.OK, {
            "last_updated": data["last_updated"],
            "next_run": _next_run.isoformat() if _next_run else None,
            "errors": data["errors"],
            "total": len(data["jobs"]),
            "us_total": sum(1 for j in data["jobs"] if j["is_us"]),
            "sponsorship_counts": {
                s: sum(1 for j in data["jobs"] if j.get("sponsorship", "unknown") == s)
                for s in ("offered", "unknown", "excluded")
            },
            "categories": sorted({j["category"] for j in data["jobs"]}),
            "category_counts": {c: sum(1 for j in data["jobs"] if j["category"] == c)
                                for c in sorted({j["category"] for j in data["jobs"]})},
            "category_counts_us": {c: sum(1 for j in data["jobs"] if j["category"] == c and j["is_us"])
                                   for c in sorted({j["category"] for j in data["jobs"]})},
            "locations": [{"name": k, "count": v}
                          for k, v in sorted(locations.items(), key=lambda kv: -kv[1])],
            "companies": len(companies),
        })


if __name__ == "__main__":
    threading.Thread(target=scheduler_loop, daemon=True).start()
    print(f"Job dashboard running on http://localhost:{PORT}/dashboard (this machine only)")
    print(f"Auto-refresh scheduled at {', '.join(f'{h}:00' for h in RUN_HOURS)} US Central time")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
