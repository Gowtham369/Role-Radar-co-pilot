"""Application history: what you have already applied to, from any tool.

Role Radar keeps its own pipeline (data/tracker.json), but most past applications
were sent by other tools. This module imports that history into
data/history.json so the dashboard can:

- mark (and by default hide) jobs you've already applied to, matched by URL or by
  company + title
- enforce per-company limits, so one employer doesn't get a pile of
  applications in a short window (default: 2 in 7 days, 4 in 14 days)
- show which kinds of roles actually got a response (`stats`)

Import a Tsenta export (CSV with columns like companyName, jobTitle, url,
createdAt, status; a tracker CSV with companyName, positionTitle, status and
applicationId adds outcomes such as REJECTED or INTERVIEWING):

    python3 history.py import-tsenta tsenta_applications.csv [tsenta_tracker.csv]
    python3 history.py stats

Nothing here leaves your machine: data/ is git-ignored.

Zero dependencies — stdlib only.
"""
import argparse
import csv
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import storage

BASE = Path(__file__).resolve().parent
HISTORY_FILE = BASE / "data" / "history.json"
TRACKER_FILE = BASE / "data" / "tracker.json"

# Tsenta application statuses that mean the application really went out.
SENT_STATUSES = {"COMPLETED", "SUBMITTED", "APPLIED", "SENT"}
POSITIVE_OUTCOMES = {"INTERVIEWING", "INTERVIEW", "OFFER", "OFFERED", "SCREEN", "PHONE_SCREEN"}
NEGATIVE_OUTCOMES = {"REJECTED", "DECLINED", "CLOSED"}

DEFAULT_CAP_7D = 2
DEFAULT_CAP_14D = 4

_LEGAL = re.compile(r"\b(inc|llc|corp|corporation|co|company|ltd|limited|plc|lp|llp|pbc|"
                    r"technologies|technology|holdings|group|the)\b")


def company_key(name):
    """'Datadog, Inc.' and 'datadog' -> 'datadog'."""
    low = _LEGAL.sub(" ", str(name or "").lower())
    return re.sub(r"[^a-z0-9]+", "", low)


def title_key(title):
    return re.sub(r"[^a-z0-9]+", " ", str(title or "").lower()).strip()


def url_key(url):
    """Compare job links without query strings, fragments or a trailing /application."""
    u = str(url or "").strip().lower().split("#")[0].split("?")[0].rstrip("/")
    u = re.sub(r"/(apply|application|apps/new)$", "", u)
    return re.sub(r"^https?://(www\.)?", "", u)


def _date(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _pick(row, *names):
    for n in names:
        if row.get(n):
            return row[n].strip()
    return ""


def parse_tsenta(apps_csv, tracker_csv=None):
    """Tsenta CSV export(s) -> list of history entries (sent applications only)."""
    outcomes = {}
    if tracker_csv:
        with open(tracker_csv, newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                status = _pick(row, "status").upper()
                app_id = _pick(row, "applicationId")
                if app_id and status:
                    outcomes[app_id] = status
    entries = []
    with open(apps_csv, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            status = _pick(row, "status").upper()
            if status not in SENT_STATUSES:
                continue  # skipped, failed and unsent forms never reached the employer
            app_id = _pick(row, "applicationId")
            entries.append({
                "source": "tsenta",
                "id": app_id,
                "company": _pick(row, "companyName", "company"),
                "title": _pick(row, "jobTitle", "positionTitle", "title"),
                "url": _pick(row, "url", "applicationUrl"),
                "applied_at": _pick(row, "createdAt", "dateApplied", "applied_at"),
                "outcome": outcomes.get(app_id, "APPLIED"),
            })
    return entries


def load():
    data = storage.read_json(HISTORY_FILE, {})
    return data if isinstance(data, dict) else {}


def save_entries(entries, source):
    """Replace every entry from `source` with `entries` (re-importing is safe)."""
    with storage.lock_for(HISTORY_FILE):
        data = load()
        kept = [e for e in data.get("entries", []) if e.get("source") != source]
        data["entries"] = kept + entries
        data.setdefault("imports", {})[source] = datetime.now(timezone.utc).isoformat(
            timespec="seconds")
        storage.write_json(HISTORY_FILE, data)
        return data


def _tracker_entries():
    """Role Radar's own pipeline, counted from the moment a job reached Applied."""
    items = storage.read_json(TRACKER_FILE, [])
    out = []
    for it in items if isinstance(items, list) else []:
        if it.get("stage") in ("applied", "interviewing", "offer", "rejected"):
            out.append({"source": "role-radar", "company": it.get("company", ""),
                        "title": it.get("title", ""), "url": it.get("url", ""),
                        "applied_at": it.get("updated_at") or it.get("saved_at") or "",
                        "outcome": (it.get("stage") or "").upper()})
    return out


class Index:
    """Fast lookups over all history: already applied? company over its cap?"""

    def __init__(self, entries, now=None):
        self.now = now or datetime.now(timezone.utc)
        self.urls, self.pairs, self.by_company = set(), set(), {}
        for e in entries:
            if e.get("url"):
                self.urls.add(url_key(e["url"]))
            ck = company_key(e.get("company"))
            if ck:
                self.pairs.add((ck, title_key(e.get("title"))))
                when = _date(e.get("applied_at"))
                if when:
                    if when.tzinfo is None:
                        when = when.replace(tzinfo=timezone.utc)
                    self.by_company.setdefault(ck, []).append(when)

    @classmethod
    def current(cls):
        return cls(load().get("entries", []) + _tracker_entries())

    def applied(self, job):
        if job.get("url") and url_key(job["url"]) in self.urls:
            return True
        return (company_key(job.get("company")), title_key(job.get("title"))) in self.pairs

    def recent(self, company, days):
        dates = self.by_company.get(company_key(company), [])
        cutoff = self.now - timedelta(days=days)
        return sum(1 for d in dates if d >= cutoff)

    def cap_reason(self, company, profile):
        cap7 = _int(profile.get("company_cap_7d"), DEFAULT_CAP_7D)
        cap14 = _int(profile.get("company_cap_14d"), DEFAULT_CAP_14D)
        n7, n14 = self.recent(company, 7), self.recent(company, 14)
        if cap7 and n7 >= cap7:
            return f"{n7} applications to this company in 7 days"
        if cap14 and n14 >= cap14:
            return f"{n14} applications to this company in 14 days"
        return ""


def _int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# Broader families for roles Role Radar doesn't list, so stats cover everything sent.
EXTRA_FAMILIES = [
    ("Security Engineer", r"secur|devsecops|appsec|cyber"),
    ("Cloud / Infrastructure", r"cloud|infra|platform|kubernetes|systems? engineer|network"),
    ("Release / Build", r"release|build|tooling|developer productivity|devex"),
    ("Full-stack / Frontend", r"full[-\s]?stack|front[-\s]?end|react"),
    ("Software / Backend", r"software|backend|back[-\s]end|developer|programmer"),
    ("IT / Operations", r"\bit\b|operations|administrator|support|analyst"),
]


def family(title):
    import scraper  # local import: scraper pulls in network helpers we don't need otherwise
    fam = scraper.categorize(title or "")
    if fam:
        return fam
    for name, pattern in EXTRA_FAMILIES:
        if re.search(pattern, title or "", re.I):
            return name
    return "Other"


def stats(entries):
    """Applications and outcomes per role family -> list of rows, most sent first."""
    rows = {}
    for e in entries:
        fam = family(e.get("title", ""))
        r = rows.setdefault(fam, {"family": fam, "sent": 0, "positive": 0, "rejected": 0})
        r["sent"] += 1
        out = (e.get("outcome") or "").upper()
        if out in POSITIVE_OUTCOMES:
            r["positive"] += 1
        elif out in NEGATIVE_OUTCOMES:
            r["rejected"] += 1
    return sorted(rows.values(), key=lambda r: -r["sent"])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    imp = sub.add_parser("import-tsenta", help="import a Tsenta applications CSV")
    imp.add_argument("applications_csv")
    imp.add_argument("tracker_csv", nargs="?")
    sub.add_parser("stats", help="applications and outcomes per role family")
    args = ap.parse_args(argv)

    if args.cmd == "import-tsenta":
        entries = parse_tsenta(args.applications_csv, args.tracker_csv)
        data = save_entries(entries, "tsenta")
        print(f"Imported {len(entries)} sent applications from Tsenta "
              f"({len(data['entries'])} history entries in total) -> {HISTORY_FILE}")
    else:
        entries = load().get("entries", []) + _tracker_entries()
        if not entries:
            sys.exit("No history yet. Run: python3 history.py import-tsenta <applications.csv>")
        print(f"{'Role family':<28}{'sent':>7}{'positive':>10}{'rejected':>10}")
        for r in stats(entries):
            print(f"{r['family']:<28}{r['sent']:>7}{r['positive']:>10}{r['rejected']:>10}")


if __name__ == "__main__":
    main()
