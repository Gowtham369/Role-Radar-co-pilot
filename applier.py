"""Auto-apply agent: opens a job application page, fills it from profile.json,
uploads the resume, and either submits (if auto_submit is on and nothing blocks)
or leaves the browser window open for manual review.

It NEVER attempts CAPTCHAs and never invents answers to custom questions —
anything it can't fill confidently is left for the user.

Usage:  python3 applier.py <apply_url> [--title T] [--company C] [--headless] [--no-submit] [--shot PATH]
"""
import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from playwright.sync_api import sync_playwright

import agent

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
    entries = json.loads(LOG_FILE.read_text()) if LOG_FILE.exists() else []
    entries.append(entry)
    LOG_FILE.parent.mkdir(exist_ok=True)
    LOG_FILE.write_text(json.dumps(entries, indent=1))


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


# Legal-status dropdowns, in priority order — the FIRST rule that matches wins.
#
# Order is load-bearing. A "U.S. Person" question routinely spells out that
# candidates requiring visa sponsorship are not U.S. Persons, so its label
# contains the word "sponsorship". Testing the sponsorship rule first answered
# "Are you a U.S. Person?" with the candidate's require_sponsorship value ("Yes")
# — a false attestation on a real application. Citizenship is tested first, and
# only ever answered from an explicit profile field.
SELECT_ANSWER_RULES = [
    ("us_person", re.compile(
        r"u\.?s\.?\s*person|\bcitizens?\b|lawful\s+permanent\s+resident|green\s+card", re.I)),
    ("require_sponsorship", re.compile(r"sponsor", re.I)),
    ("work_authorized_us", re.compile(r"authoriz|legally.*work|right to work", re.I)),
]


def answer_selects(page, profile):
    """Answer legal-status dropdowns from explicit profile fields only.

    Returns (answered, sensitive) — `sensitive` lists the legal attestations that
    were filled, which the caller uses to hold auto-submit for human review. A
    wrong answer here is a misrepresentation to an employer, not a typo.
    """
    answered, sensitive = [], []
    for el in page.query_selector_all("select"):
        if not el.is_visible() or el.input_value():
            continue
        label = label_for(el)
        if not label:
            continue
        for key, pattern in SELECT_ANSWER_RULES:
            if not pattern.search(label):
                continue
            answer = profile.get(key)
            # No explicit value in the profile means we do not know — leave it
            # blank for the human rather than guessing on a legal question.
            if answer:
                try:
                    el.select_option(label=answer)
                    answered.append(f"{key}={answer}: {label[:60]}")
                    sensitive.append(f"{key}={answer}")
                except Exception:
                    pass
            break  # first matching rule decides; never fall through to a looser one
    return answered, sensitive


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
    args = ap.parse_args()

    profile = json.loads(PROFILE_FILE.read_text())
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
            answered, sensitive = answer_selects(page, profile)
            ai_filled = ai_fill_questions(page, profile, args.company, args.title)
            blockers = find_blockers(page)

            ai_note = (["AI drafted answers — auto-submit held for your review"]
                       if ai_filled else [])
            legal_note = (["legal-status answers filled — auto-submit held for your review: "
                           + ", ".join(sensitive)] if sensitive else [])
            entry["notes"] = (filled
                              + ([f"resume uploaded"] if resume_ok else ["resume NOT uploaded"])
                              + [f"answered: {a}" for a in answered]
                              + ai_filled + ai_note + legal_note + blockers)

            if args.shot:
                page.wait_for_timeout(2000)
                page.screenshot(path=args.shot, full_page=True)

            # --submit forces auto-submit for this job; --no-submit always wins;
            # otherwise fall back to the profile default.
            want_submit = (args.submit or profile.get("auto_submit")) and not args.no_submit
            # AI-drafted answers and legal-status attestations (citizenship, visa
            # sponsorship, work authorization) always pause for human review —
            # never auto-submitted, whatever auto_submit says.
            if want_submit and not blockers and not ai_filled and not sensitive:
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
