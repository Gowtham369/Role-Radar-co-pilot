"""Auto-apply agent: opens a job application page, fills it from profile.json,
uploads the resume, and either submits (if auto_submit is on and nothing blocks)
or leaves the browser window open for manual review.

It NEVER attempts CAPTCHAs and never invents answers to custom questions —
anything it can't fill confidently is left for the user.

Usage:  python3 applier.py [--title=T] [--company=C] [--headless] [--no-submit] [--shot PATH] -- <apply_url>
"""
import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

import agent
import answers
import storage

BASE = Path(__file__).resolve().parent
PROFILE_FILE = BASE / "profile.json"
LOG_FILE = BASE / "data" / "applications.json"

TEXT_FIELD_PATTERNS = [
    ("first_name", r"first\s*name|given\s*name"),
    ("last_name", r"last\s*name|family\s*name|surname"),
    ("full_name", r"^(full\s*)?name\s*\*?$"),
    ("email", r"e-?mail"),
    ("phone", r"phone|mobile"),
    ("location", r"location|current\s*city|^city"),
    ("linkedin", r"linked\s*-?in"),
    ("website", r"website|portfolio|personal\s*site|github"),
]
COVER_LETTER_RE = re.compile(r"cover\s*letter|why.*join|why.*interested", re.I)
CAPTCHA_SELECTOR = ("iframe[src*='recaptcha'], iframe[src*='hcaptcha'], "
                    ".g-recaptcha, .h-captcha, [data-sitekey]")
SUBMIT_RE = re.compile(r"submit|send application|apply", re.I)


def log_entry(entry):
    # Atomic write: the dashboard may read this file while an application runs.
    storage.append_json_list(LOG_FILE, entry, keep=1000)


def label_for(el):
    """Best-effort human label for a form control."""
    for getter in (
        lambda: el.get_attribute("aria-label"),
        lambda: el.evaluate(
            "e => { const l = e.labels && e.labels[0]; return l ? l.innerText : null }"),
        lambda: el.get_attribute("placeholder"),
        lambda: el.get_attribute("name"),
        lambda: el.get_attribute("id"),
    ):
        try:
            value = getter()
        except Exception:
            value = None
        if value and value.strip():
            return value.strip()
    return ""


def fill_text_fields(page, profile):
    filled = []
    profile = dict(profile)
    profile["full_name"] = f"{profile.get('first_name', '')} {profile.get('last_name', '')}".strip()
    for el in page.query_selector_all(
            "input[type='text'], input[type='email'], input[type='tel'], input:not([type]), textarea"):
        if not el.is_visible() or el.input_value():
            continue
        label = label_for(el)
        if not label:
            continue
        if el.evaluate("e => e.tagName") == "TEXTAREA" and COVER_LETTER_RE.search(label):
            if profile.get("cover_letter"):
                el.fill(profile["cover_letter"])
                filled.append(f"cover letter ({label[:40]})")
            continue
        if len(label) > 60:
            continue  # long labels are custom questions — never guess those
        for key, pattern in TEXT_FIELD_PATTERNS:
            if re.search(pattern, label, re.I) and profile.get(key):
                el.fill(profile[key])
                filled.append(f"{key} ({label[:40]})")
                break
    return filled


def with_overrides(profile, resume="", cover_letter=""):
    """Per-job tailored files (from tailor.py) take the place of the profile's."""
    profile = dict(profile)
    if resume and Path(resume).is_file():
        profile["resume_path"] = resume
    if cover_letter and Path(cover_letter).is_file():
        profile["cover_letter"] = Path(cover_letter).read_text(encoding="utf-8").strip()
    return profile


def upload_resume(page, profile):
    resume = profile.get("resume_path", "")
    if not resume or not Path(resume).expanduser().is_file():
        return False
    for el in page.query_selector_all("input[type='file']"):
        label = (label_for(el) + " " + (el.get_attribute("accept") or "")).lower()
        if "cover" in label:
            continue
        el.set_input_files(str(Path(resume).expanduser()))
        return True
    return False


def answer_selects(page, profile):
    """Answer yes/no dropdowns for work authorization & sponsorship only."""
    answered = []
    wanted = [
        (re.compile(r"authoriz|legally.*work|right to work", re.I), profile.get("work_authorized_us")),
        (re.compile(r"sponsor", re.I), profile.get("require_sponsorship")),
    ]
    for el in page.query_selector_all("select"):
        if not el.is_visible() or el.input_value():
            continue
        label = label_for(el)
        for pattern, answer in wanted:
            if label and pattern.search(label) and answer:
                try:
                    el.select_option(label=answer)
                    answered.append(label[:50])
                except Exception:
                    pass
                break
    return answered


def bank_fill_questions(page):
    """Fill questions from your saved answer bank (answers.py).

    Returns (filled, held): `held` lists close (not exact) matches, which hold
    the application for your review like AI-drafted answers do.
    """
    items = answers.load()
    if not items:
        return [], []
    filled, held = [], []
    for el in page.query_selector_all("textarea, input[type='text'], input:not([type]), select"):
        try:
            if not el.is_visible() or el.input_value():
                continue
            label = label_for(el)
            if not label or len(label) < 6:
                continue
            is_select = el.evaluate("e => e.tagName") == "SELECT"
            options = None
            if is_select:
                options = [o.inner_text().strip() for o in el.query_selector_all("option")]
                options = [o for o in options if o]
            hit = answers.lookup(label, options=options, items=items)
            if not hit:
                continue
            if is_select:
                el.select_option(label=hit["answer"])
            else:
                el.fill(hit["answer"])
            note = f"saved answer: {label[:45]}"
            filled.append(note)
            if not hit["exact"]:
                held.append(note)
        except Exception:
            continue
    return filled, held


def ai_fill_questions(page, profile, company="", title=""):
    """Draft answers to the leftover free-text / select questions via the AI agent.

    Runs only when the user has enabled it AND the agent is configured. Anything
    the agent fills is reported so the caller can force a human review before
    submitting — AI-drafted answers are never auto-submitted.
    """
    if not profile.get("ai_answer_questions") or not agent.enabled():
        return []
    filled = []
    for el in page.query_selector_all("textarea, input[type='text'], input:not([type])"):
        try:
            if not el.is_visible() or el.input_value():
                continue
        except Exception:
            continue
        label = label_for(el)
        if not label or len(label) < 8:
            continue  # too short to be a real screening question
        kind = "textarea" if el.evaluate("e => e.tagName") == "TEXTAREA" else "text"
        res = agent.answer_question(label, profile, kind=kind, company=company, title=title)
        if res["can_answer"] and res["answer"]:
            try:
                el.fill(res["answer"])
                filled.append(f"AI answered: {label[:45]}")
            except Exception:
                pass
    for el in page.query_selector_all("select"):
        try:
            if not el.is_visible() or el.input_value():
                continue
        except Exception:
            continue
        label = label_for(el)
        if not label:
            continue
        options = [o.inner_text().strip() for o in el.query_selector_all("option")]
        options = [o for o in options if o and o.lower() not in
                   ("select...", "select", "choose", "choose...", "-", "--")]
        if not options:
            continue
        res = agent.answer_question(label, profile, kind="select", options=options,
                                    company=company, title=title)
        if res["can_answer"] and res["answer"] in options:
            try:
                el.select_option(label=res["answer"])
                filled.append(f"AI answered: {label[:45]}")
            except Exception:
                pass
    return filled


def find_blockers(page):
    blockers = []
    if page.query_selector(CAPTCHA_SELECTOR):
        blockers.append("CAPTCHA on page (left for you — never automated)")
    unfilled = 0
    for el in page.query_selector_all("input[required], textarea[required], select[required], "
                                      "[aria-required='true']"):
        try:
            if el.is_visible() and not el.input_value():
                unfilled += 1
        except Exception:
            pass
    if unfilled:
        blockers.append(f"{unfilled} required field(s) still empty (custom questions)")
    return blockers


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--title", default="")
    ap.add_argument("--company", default="")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--submit", action="store_true",
                    help="force auto-submit for this run (per-job override)")
    ap.add_argument("--no-submit", action="store_true")
    ap.add_argument("--shot", default="", help="save a screenshot here after filling")
    ap.add_argument("--resume", default="", help="upload this resume instead of the profile's")
    ap.add_argument("--cover-letter", default="",
                    help="text file whose contents fill the cover letter box for this job")
    args = ap.parse_args()
    if urlparse(args.url).scheme != "https":
        ap.error("the application URL must start with https://")

    profile = storage.read_json(PROFILE_FILE)
    if not isinstance(profile, dict):
        sys.exit("profile.json is missing — fill in the Profile page first.")
    profile = with_overrides(profile, args.resume, args.cover_letter)
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "url": args.url, "title": args.title, "company": args.company,
        "status": "started", "notes": [],
    }

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=args.headless)
        page = browser.new_page(viewport={"width": 1280, "height": 950})
        try:
            page.goto(args.url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(2500)

            # Greenhouse/Lever postings often need an "Apply" click to reveal the form
            if not page.query_selector("input[type='file'], form input[type='email']"):
                for btn in page.query_selector_all("a, button"):
                    text = (btn.inner_text() or "").strip().lower()
                    if text in ("apply", "apply now", "apply for this job", "apply for this position"):
                        btn.click()
                        page.wait_for_timeout(2500)
                        break

            filled = fill_text_fields(page, profile)
            resume_ok = upload_resume(page, profile)
            page.wait_for_timeout(1500)  # let async resume upload begin
            answered = answer_selects(page, profile)
            bank_filled, bank_held = bank_fill_questions(page)
            ai_filled = ai_fill_questions(page, profile, args.company, args.title)
            blockers = find_blockers(page)

            ai_note = (["AI drafted answers — auto-submit held for your review"]
                       if ai_filled else [])
            if bank_held:
                ai_note.append("close-match saved answers — auto-submit held for your review")
            entry["notes"] = (filled
                              + (["resume uploaded"] if resume_ok else ["resume NOT uploaded"])
                              + [f"answered: {a}" for a in answered] + bank_filled + ai_filled
                              + ai_note + blockers)

            if args.shot:
                page.wait_for_timeout(2000)
                page.screenshot(path=args.shot, full_page=True)

            # --submit forces auto-submit for this job; --no-submit always wins;
            # otherwise fall back to the profile default.
            want_submit = (args.submit or profile.get("auto_submit")) and not args.no_submit
            # AI-drafted answers always pause for human review — never auto-submitted.
            if want_submit and not blockers and not ai_filled and not bank_held:
                for btn in page.query_selector_all("button[type='submit'], input[type='submit'], button"):
                    text = (btn.inner_text() or btn.get_attribute("value") or "").strip()
                    if btn.is_visible() and text and len(text) < 32 and SUBMIT_RE.search(text):
                        btn.click()
                        page.wait_for_timeout(4000)
                        entry["status"] = "submitted"
                        break
                else:
                    entry["status"] = "filled_no_submit_button"
            elif args.headless:
                entry["status"] = "dry_run_filled"
            else:
                entry["status"] = "filled_awaiting_your_review"
                # Keep the window open until the user closes it.
                try:
                    page.wait_for_event("close", timeout=0)
                except Exception:
                    pass
                entry["status"] = "review_window_closed"
        except Exception as exc:
            entry["status"] = "error"
            entry["notes"].append(str(exc)[:300])
        finally:
            log_entry(entry)
            try:
                browser.close()
            except Exception:
                pass
    print(json.dumps(entry, indent=1))


if __name__ == "__main__":
    main()
