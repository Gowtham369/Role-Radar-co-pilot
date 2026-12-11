"""Job dashboard web server — stdlib only.

Routes:
  /login            sign-in page (credentials in auth.json — change via set_password.py)
  /logout           end the session
  /dashboard        US-focused dashboard (default view)
  /new_positions    explore roles across any locations (multi-select)
  /recent           roles grouped by posting age
  /tracker          application pipeline (kanban)
  /profile          applicant profile, skills, AI-answer settings
  /api/jobs         job data as JSON (filters: us_only, categories, locations, q,
                    sort=match, sponsor=1)
  /api/meta         locations, categories, companies, last-updated, H-1B index
  /api/refresh      POST — re-run the scraper

Run:  python3 server.py
Serves on http://127.0.0.1:8765. To reach it from other devices on your
network, set ROLE_RADAR_HOST=0.0.0.0 (in the shell or .env) — the dashboard
holds your profile and can launch applications, so only do that on a network
you trust.
"""
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent


def load_env():
    """Load KEY=VALUE lines from a local .env into the environment (without
    overwriting anything already set). Keeps secrets out of shell history; the
    file is git-ignored and never web-served, and the applier subprocess inherits
    these values. Runs before the other imports so they all see e.g.
    ANTHROPIC_API_KEY and ROLE_RADAR_MODEL."""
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

import agent      # noqa: E402  (needs the .env loaded first)
import answers    # noqa: E402
import auth       # noqa: E402
import filters    # noqa: E402
import history    # noqa: E402
import matching   # noqa: E402
import scraper    # noqa: E402
import sponsors   # noqa: E402
import storage    # noqa: E402
import tailor     # noqa: E402

STATIC = BASE / "static"
DATA_FILE = BASE / "data" / "jobs.json"
PROFILE_FILE = BASE / "profile.json"
APPLICATIONS_FILE = BASE / "data" / "applications.json"
TRACKER_FILE = BASE / "data" / "tracker.json"

HOST = os.environ.get("ROLE_RADAR_HOST", "127.0.0.1")
PORT = int(os.environ.get("ROLE_RADAR_PORT", "8765"))
MAX_BODY = 1024 * 1024  # largest request body accepted (1 MB)

MIME = {".html": "text/html", ".css": "text/css", ".js": "application/javascript",
        ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png",
        ".pdf": "application/pdf", ".txt": "text/plain"}

# Pages are only ever served from this origin; inline <script>/<style> blocks
# in the HTML pages are why 'unsafe-inline' is still needed.
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}

PAGES = {
    "/dashboard": "dashboard.html",
    "/new_positions": "new_positions.html",
    "/recent": "recent.html",
    "/profile": "profile.html",
    "/tracker": "tracker.html",
}

SESSIONS = auth.Sessions()
THROTTLE = auth.Throttle()
_refresh_lock = threading.Lock()

# Pipeline stages a tracked job can move through, in order.
STAGES = ["saved", "applied", "interviewing", "offer", "rejected"]

PROFILE_KEYS = ["first_name", "last_name", "email", "phone", "location", "linkedin",
                "website", "resume_path", "cover_letter", "skills", "experience_summary",
                "master_resume", "work_authorized_us", "require_sponsorship", "auto_submit",
                "ai_answer_questions", "strict_filters", "exclude_title_words",
                "max_years_required", "company_cap_7d", "company_cap_14d"]

# Posting stances that rule a role out for someone who needs a visa.
VISA_BLOCKERS = ("refuses", "citizens_only")


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _text(value, limit=2000):
    return str(value or "")[:limit]


# ----------------------------------------------------------------- profile

def load_profile():
    profile = storage.read_json(PROFILE_FILE, {})
    return profile if isinstance(profile, dict) else {}


def needs_sponsorship(profile):
    return str(profile.get("require_sponsorship", "")).strip().lower() in ("yes", "true")


# ----------------------------------------------------------------- tracker

def load_tracker():
    items = storage.read_json(TRACKER_FILE, [])
    return items if isinstance(items, list) else []


def upsert_tracked(job, stage=None, notes=None):
    """Add a job to the pipeline or update it in place (keyed by URL)."""
    if stage not in STAGES:
        stage = None
    with storage.lock_for(TRACKER_FILE):
        items = load_tracker()
        item = next((it for it in items if it.get("url") == job.get("url")), None)
        if item is None:
            item = {"url": _text(job.get("url")), "title": "", "company": "", "category": "",
                    "stage": "saved", "notes": "", "saved_at": _now()}
            items.append(item)
        if stage:
            item["stage"] = stage
        if notes is not None:
            item["notes"] = _text(notes, 10000)
        for key in ("title", "company", "category"):
            if job.get(key):
                item[key] = _text(job[key], 300)
        item["updated_at"] = _now()
        storage.write_json(TRACKER_FILE, items)
        return item


def delete_tracked(url):
    with storage.lock_for(TRACKER_FILE):
        items = [it for it in load_tracker() if it.get("url") != url]
        storage.write_json(TRACKER_FILE, items)
        return items


# --------------------------------------------------------------- scheduler

# Auto-refresh schedule: 3 AM, 7 AM, 10 AM, 3 PM US Central time
CENTRAL = ZoneInfo("America/Chicago")
RUN_HOURS = (3, 7, 10, 15)
_next_run = None


def next_run_time():
    now = datetime.now(CENTRAL)
    slots = [datetime(now.year, now.month, now.day, h, tzinfo=CENTRAL) + timedelta(days=d)
             for d in (0, 1) for h in RUN_HOURS]
    return min(t for t in slots if t > now)


def run_refresh():
    """Scrape once unless a refresh is already running -> (jobs, errors) or None."""
    if not _refresh_lock.acquire(blocking=False):
        return None
    try:
        return scraper.scrape(verbose=False)
    finally:
        _refresh_lock.release()


def scheduler_loop():
    global _next_run
    while True:
        _next_run = next_run_time()
        time.sleep(max((_next_run - datetime.now(CENTRAL)).total_seconds(), 1))
        try:
            result = run_refresh()
            if result:
                jobs, errors = result
                print(f"[scheduler] {datetime.now(CENTRAL):%Y-%m-%d %H:%M %Z}: "
                      f"refreshed {len(jobs)} jobs ({len(errors)} boards failed)")
        except Exception as exc:
            print(f"[scheduler] refresh failed: {exc}")


def load_data():
    data = storage.read_json(DATA_FILE)
    if not isinstance(data, dict):
        return {"last_updated": None, "errors": [], "jobs": []}
    return data


# ------------------------------------------------------------- job queries

def is_sponsor_friendly(job):
    """Employer has a strong/moderate DOL filing record, or the posting offers sponsorship."""
    tier = (job.get("sponsor") or {}).get("tier")
    return job.get("visa") == "offers" or (tier in sponsors.SPONSOR_TIERS
                                           and job.get("visa") not in VISA_BLOCKERS)


def query_jobs(data, q, profile):
    """Filter, score and sort jobs for /api/jobs. `q` is a parse_qs dict."""
    def arg(name):
        return q.get(name, [""])[0]

    jobs = data.get("jobs", [])
    if arg("us_only") == "1":
        jobs = [j for j in jobs if j.get("is_us")]
    cats = set(arg("categories").split("|")) - {""}
    if cats:
        jobs = [j for j in jobs if j.get("category") in cats]
    locs = {loc.lower() for loc in arg("locations").split("|")} - {""}
    if locs:
        jobs = [j for j in jobs if any(loc in j.get("location", "").lower() for loc in locs)]
    search = arg("q").strip().lower()
    if search:
        jobs = [j for j in jobs
                if any(search in (j.get(k) or "").lower()
                       for k in ("title", "company", "location", "summary"))]

    hidden = 0
    if needs_sponsorship(profile):
        kept = [j for j in jobs if j.get("visa") not in VISA_BLOCKERS]
        hidden, jobs = len(jobs) - len(kept), kept
    if arg("sponsor") == "1":
        jobs = [j for j in jobs if is_sponsor_friendly(j)]

    # Strict filters (seniority, years, clearance, contract...) and history
    # (already applied, per-company caps). show_filtered=1 shows them anyway,
    # each with the reason it would have been hidden.
    show_filtered = arg("show_filtered") == "1"
    strict = filters.strict_enabled(profile)
    seen = history.Index.current()
    kept, hidden_by = [], {}
    for j in jobs:
        why = filters.reasons(j, profile) if strict else []
        if seen.applied(j):
            why.append("already applied")
        else:
            cap = seen.cap_reason(j.get("company"), profile)
            if cap:
                why.append(cap)
        if why and not show_filtered:
            key = filters.bucket(why[0])
            hidden_by[key] = hidden_by.get(key, 0) + 1
            continue
        kept.append(dict(j, filtered=why) if why else j)
    jobs = kept

    # Annotate every job with a match score against the saved skills, and
    # with its AI rank when one is cached for the current profile. The full
    # posting text stays on the server (it's only for ranking and tailoring).
    skills = matching.parse_skills(profile.get("skills", ""))
    ai = tailor.ranks_for(jobs, profile)
    jobs = [{k: v for k, v in dict(j, **matching.score_job(j, skills),
                                   ai=public_rank(ai.get(j.get("url")))).items()
             if k != "description"} for j in jobs]
    if arg("sort") == "ai":
        jobs.sort(key=lambda j: ((j.get("ai") or {}).get("score", -1), j.get("match_pct") or 0),
                  reverse=True)
    elif skills and arg("sort") == "match":
        jobs.sort(key=lambda j: (j.get("match_pct") or 0,
                                 -sponsors.TIER_ORDER.get((j.get("sponsor") or {}).get("tier"), 9),
                                 j.get("posted_at") or ""),
                  reverse=True)
    return {"last_updated": data.get("last_updated"), "count": len(jobs),
            "has_skills": bool(skills), "needs_sponsorship": needs_sponsorship(profile),
            "hidden_no_sponsorship": hidden, "hidden_by": hidden_by,
            "hidden_filtered": sum(hidden_by.values()), "jobs": jobs}


def public_rank(rank):
    if not rank:
        return None
    return {k: rank.get(k) for k in ("score", "verdict", "scores", "strengths", "gaps")}


def find_job(data, url):
    return next((j for j in data.get("jobs", []) if j.get("url") == url), None)


def job_meta(data):
    jobs = data.get("jobs", [])
    locations, companies, cat_all, cat_us = {}, set(), {}, {}
    for j in jobs:
        for part in j.get("location", "").split(";"):
            part = part.strip()
            if part:
                locations[part] = locations.get(part, 0) + 1
        companies.add(j.get("company"))
        cat = j.get("category")
        cat_all[cat] = cat_all.get(cat, 0) + 1
        cat_us.setdefault(cat, 0)
        if j.get("is_us"):
            cat_us[cat] += 1
    cats = sorted(c for c in cat_all if c)
    return {
        "last_updated": data.get("last_updated"),
        "next_run": _next_run.isoformat() if _next_run else None,
        "errors": data.get("errors", []),
        "total": len(jobs),
        "us_total": sum(1 for j in jobs if j.get("is_us")),
        "categories": cats,
        "category_counts": {c: cat_all[c] for c in cats},
        "category_counts_us": {c: cat_us[c] for c in cats},
        "locations": [{"name": k, "count": v}
                      for k, v in sorted(locations.items(), key=lambda kv: -kv[1])],
        "companies": len(companies),
        "sponsor_friendly": sum(1 for j in jobs if is_sponsor_friendly(j)),
        "h1b_index": sponsors.index_info(),
    }


def apply_command(url, title, company, submit, resume=None, cover_letter=None):
    """argv for the applier. Values go in --opt=value form and the URL after
    `--`, so a title starting with "-" can never be read as a flag."""
    cmd = [sys.executable, str(BASE / "applier.py"),
           f"--title={title}", f"--company={company}",
           "--submit" if submit else "--no-submit"]
    if resume:
        cmd.append(f"--resume={resume}")
    if cover_letter:
        cmd.append(f"--cover-letter={cover_letter}")
    return cmd + ["--", url]


def tailored_view(meta):
    """What the dashboard shows for a tailored job (no resume text in bulk)."""
    files = {stem: f"/api/tailored/file?key={meta['key']}&name={name}"
             for stem, name in (meta.get("files") or {}).items()}
    for stem in ("resume", "cover_letter"):
        files[stem + "_text"] = f"/api/tailored/file?key={meta['key']}&name={stem}.txt"
    return {"exists": True, "key": meta.get("key"), "created_at": meta.get("created_at"),
            "files": files, "has_pdf": str((meta.get("files") or {}).get("resume", "")).endswith(".pdf"),
            "requirements": meta.get("requirements", []), "review": meta.get("review", {}),
            "keywords": meta.get("keywords", []), "warnings": meta.get("warnings", []),
            "cost_usd": meta.get("cost_usd")}


def valid_job_url(url):
    parts = urlparse(url or "")
    return parts.scheme == "https" and bool(parts.hostname) and not parts.username


# ----------------------------------------------------------------- handler

class BadRequest(Exception):
    pass


class Handler(BaseHTTPRequestHandler):
    server_version = "RoleRadar"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass

    # -- responses

    def _headers(self):
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)

    def _send(self, status, body, content_type="application/json", cookie=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self._headers()
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path):
        if not path.is_file():
            return self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})
        self._send(HTTPStatus.OK, path.read_bytes(), MIME.get(path.suffix, "text/plain"))

    def _redirect(self, location, cookie=None):
        self.send_response(HTTPStatus.FOUND)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self._headers()
        self.end_headers()

    # -- request helpers

    def _session_token(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "session":
                return value
        return None

    def _is_authed(self):
        return SESSIONS.valid(self._session_token())

    def _same_origin(self):
        """Refuse cross-site POSTs (CSRF). Browsers send Origin on every POST;
        a request without Origin or Referer (curl, scripts) is allowed."""
        source = self.headers.get("Origin") or self.headers.get("Referer")
        if not source:
            return True
        return urlparse(source).netloc == (self.headers.get("Host") or "")

    def _read_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise BadRequest("bad Content-Length")
        if length < 0 or length > MAX_BODY:
            raise BadRequest("request body too large")
        return self.rfile.read(length)

    def _read_json(self):
        try:
            body = json.loads(self._read_body().decode("utf-8") or "{}")
        except (UnicodeDecodeError, ValueError):
            raise BadRequest("body is not valid JSON")
        if not isinstance(body, dict):
            raise BadRequest("body must be a JSON object")
        return body

    # -- routing

    def do_GET(self):
        parsed = urlparse(self.path)
        route = parsed.path.rstrip("/") or "/"

        if route == "/login":
            return self._send_file(STATIC / "login.html")
        if route == "/logout":
            SESSIONS.revoke(self._session_token())
            return self._redirect("/login", cookie="session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0")
        if not self._is_authed():
            if route.startswith("/api/"):
                return self._send(HTTPStatus.UNAUTHORIZED, {"error": "not signed in"})
            return self._redirect("/login")

        if route == "/":
            self._redirect("/dashboard")
        elif route in PAGES:
            self._send_file(STATIC / PAGES[route])
        elif route.startswith("/static/"):
            root = STATIC.resolve()
            target = (STATIC / route[len("/static/"):]).resolve()
            if root in target.parents:
                self._send_file(target)
            else:
                self._send(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
        elif route == "/api/jobs":
            self._send(HTTPStatus.OK, query_jobs(load_data(), parse_qs(parsed.query), load_profile()))
        elif route == "/api/meta":
            self._send(HTTPStatus.OK, job_meta(load_data()))
        elif route == "/api/tracker":
            self._send(HTTPStatus.OK, {"stages": STAGES, "items": load_tracker()})
        elif route == "/api/agent_status":
            self._send(HTTPStatus.OK, agent.status())
        elif route == "/api/profile":
            self._send(HTTPStatus.OK, load_profile())
        elif route == "/api/answers":
            self._send(HTTPStatus.OK, answers.load())
        elif route == "/api/tailored":
            url = parse_qs(parsed.query).get("url", [""])[0]
            meta = tailor.load_tailored(url) if url else None
            self._send(HTTPStatus.OK, tailored_view(meta) if meta else {"exists": False})
        elif route == "/api/tailored/file":
            self._tailored_file(parse_qs(parsed.query))
        elif route == "/api/applications":
            apps = storage.read_json(APPLICATIONS_FILE, [])
            self._send(HTTPStatus.OK, list(reversed(apps if isinstance(apps, list) else []))[:50])
        else:
            self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_POST(self):
        route = urlparse(self.path).path.rstrip("/")
        if not self._same_origin():
            return self._send(HTTPStatus.FORBIDDEN, {"error": "cross-site request refused"})
        try:
            if route == "/login":
                return self._login()
            if not self._is_authed():
                return self._send(HTTPStatus.UNAUTHORIZED, {"error": "not signed in"})
            handler = {
                "/api/profile": self._save_profile,
                "/api/draft_answer": self._draft_answer,
                "/api/tracker": self._track,
                "/api/tracker/delete": self._untrack,
                "/api/apply": self._apply,
                "/api/refresh": self._refresh,
                "/api/answers": self._save_answer,
                "/api/answers/delete": self._delete_answer,
                "/api/rank": self._rank,
                "/api/tailor": self._tailor,
            }.get(route)
            if handler is None:
                return self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})
            handler()
        except BadRequest as exc:
            self._send(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    # -- POST handlers

    def _login(self):
        client = self.client_address[0]
        if THROTTLE.blocked(client):
            return self._redirect("/login?error=locked")
        form = parse_qs(self._read_body().decode("utf-8", "replace"))
        user = form.get("username", [""])[0]
        pw = form.get("password", [""])[0]
        if not auth.check_login(user, pw):
            THROTTLE.fail(client)
            return self._redirect("/login?error=1")
        THROTTLE.reset(client)
        token = SESSIONS.create()
        self._redirect("/dashboard", cookie=(f"session={token}; Path=/; HttpOnly; SameSite=Lax; "
                                              f"Max-Age={auth.SESSION_TTL}"))

    def _save_profile(self):
        incoming = self._read_json()
        with storage.lock_for(PROFILE_FILE):
            profile = load_profile()
            for key in PROFILE_KEYS:
                if key in incoming:
                    value = incoming[key]
                    if not isinstance(value, (str, bool, int, float)) and value is not None:
                        raise BadRequest(f"{key} must be text or true/false")
                    profile[key] = value[:20000] if isinstance(value, str) else value
            storage.write_json(PROFILE_FILE, profile, mode=0o600)
        self._send(HTTPStatus.OK, {"status": "saved"})

    def _draft_answer(self):
        question = _text(self._read_json().get("question"), 4000).strip()
        if not question:
            raise BadRequest("empty question")
        self._send(HTTPStatus.OK, agent.answer_question(question, load_profile(), kind="textarea"))

    def _save_answer(self):
        body = self._read_json()
        try:
            items = answers.save(_text(body.get("question"), 500), _text(body.get("answer"), 5000))
        except ValueError as exc:
            raise BadRequest(str(exc))
        self._send(HTTPStatus.OK, items)

    def _delete_answer(self):
        self._send(HTTPStatus.OK, answers.remove(_text(self._read_json().get("question"), 500)))

    def _track(self):
        job = self._read_json()
        if not job.get("url"):
            raise BadRequest("missing url")
        item = upsert_tracked(job, stage=job.get("stage"), notes=job.get("notes"))
        self._send(HTTPStatus.OK, {"status": "ok", "item": item})

    def _untrack(self):
        delete_tracked(self._read_json().get("url", ""))
        self._send(HTTPStatus.OK, {"status": "removed"})

    def _apply(self):
        job = self._read_json()
        url = _text(job.get("url"))
        if not valid_job_url(url):
            raise BadRequest("bad job url")
        profile = load_profile()
        missing = [k for k in ("first_name", "last_name", "email") if not profile.get(k)]
        # "Use tailored resume" in the approval modal: hand the applier this
        # job's tailored PDF and cover letter instead of the profile defaults.
        tailored_resume = tailored_cover = None
        if job.get("use_tailored") is True:
            tailored_resume = tailor.tailored_file(url, "resume.pdf")
            tailored_cover = tailor.tailored_file(url, "cover_letter.txt")
        resume = str(tailored_resume) if tailored_resume else profile.get("resume_path", "")
        if not resume or not Path(resume).expanduser().is_file():
            missing.append("resume_path (file not found)")
        if missing:
            return self._send(HTTPStatus.CONFLICT, {"error": "profile incomplete", "missing": missing})
        # Per-job override from the approval modal (True/False); falls back
        # to the profile default when the client doesn't send one.
        override = job.get("auto_submit")
        submit = override if isinstance(override, bool) else bool(profile.get("auto_submit"))
        cmd = apply_command(url, _text(job.get("title"), 300), _text(job.get("company"), 300), submit,
                            resume=tailored_resume, cover_letter=tailored_cover)
        subprocess.Popen(cmd, cwd=str(BASE), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # Launching an application moves the job into the "applied" column.
        upsert_tracked(job, stage="applied")
        self._send(HTTPStatus.OK, {
            "status": "launched",
            "mode": ("auto-submit (holds for CAPTCHAs or AI-drafted answers)"
                     if submit else "fill, then leave open for your review"),
        })

    def _rank(self):
        """AI-rank the jobs the dashboard is showing (top ones without a current rank)."""
        body = self._read_json()
        urls = body.get("urls")
        if not isinstance(urls, list) or not urls:
            raise BadRequest("urls must be a non-empty list")
        data = load_data()
        by_url = {j.get("url"): j for j in data.get("jobs", [])}
        jobs = [by_url[u] for u in urls[:200] if isinstance(u, str) and u in by_url]
        limit = body.get("limit") if isinstance(body.get("limit"), int) else 10
        result = tailor.rank_jobs(jobs, load_profile(), limit=limit, force=body.get("force") is True)
        self._send(HTTPStatus.OK, dict(result, budget=agent.budget_status()))

    def _tailor(self):
        """Draft, review and fact-check a resume and cover letter for one job.
        Takes a minute or two; the browser waits on this request."""
        body = self._read_json()
        url = _text(body.get("url"))
        job = find_job(load_data(), url) if valid_job_url(url) else None
        if not job:
            raise BadRequest("unknown job")
        pasted = _text(body.get("description"), tailor.TAILOR_DESC_CHARS).strip()
        if pasted:
            job = dict(job, description=pasted)
        meta = tailor.tailor(job, load_profile())
        if meta.get("error"):
            code = HTTPStatus.UNPROCESSABLE_ENTITY if meta["error"] == "need_posting" else HTTPStatus.CONFLICT
            return self._send(code, meta)
        self._send(HTTPStatus.OK, tailored_view(meta))

    def _tailored_file(self, q):
        key = q.get("key", [""])[0]
        name = q.get("name", [""])[0]
        if not tailor.valid_key(key) or name not in tailor.FILE_NAMES:
            return self._send(HTTPStatus.BAD_REQUEST, {"error": "bad file request"})
        path = tailor.TAILORED_DIR / key / name
        if not path.is_file():
            return self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})
        self._send(HTTPStatus.OK, path.read_bytes(), MIME.get(path.suffix, "text/plain"))

    def _refresh(self):
        try:
            result = run_refresh()
        except Exception as exc:
            return self._send(HTTPStatus.INTERNAL_SERVER_ERROR, {"status": "error", "detail": str(exc)})
        if result is None:
            return self._send(HTTPStatus.CONFLICT, {"status": "refresh already running"})
        jobs, errors = result
        self._send(HTTPStatus.OK, {"status": "ok", "jobs": len(jobs), "errors": errors})


def main():
    if not auth.AUTH_FILE.exists():
        print("No auth.json yet. Create a login first: python3 set_password.py", file=sys.stderr)
        return 1
    if not sponsors.index_installed():
        print("Tip: run `python3 sponsors.py install` once to add H-1B sponsor badges.")
    threading.Thread(target=scheduler_loop, daemon=True).start()
    where = "all interfaces — reachable from your network" if HOST in ("0.0.0.0", "::") else "this computer only"
    print(f"Role Radar running on http://localhost:{PORT}/dashboard ({where})")
    print(f"Auto-refresh scheduled at {', '.join(f'{h}:00' for h in RUN_HOURS)} US Central time")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
