"""Stricter job filters: hide roles that are a poor fit before they reach the list.

These are the same rules the daily Tsenta routine applied by hand, so Role Radar
can take over without spraying applications at roles that never reply:

- title seniority above the target band (Staff, Principal, Lead, Manager, ...)
- support / help-desk / DBA titles that are not DevOps work
- postings that ask for more years of experience than `max_years_required`
- security clearance or citizenship requirements
- contract, temporary, part-time and internship roles

`scan_posting` runs once per job at scrape time (it needs the full posting text,
which is not kept on disk) and stores small flags on the job. `reasons` runs at
query time against those flags and the profile's settings, so changing a
setting takes effect without a refresh.

Zero dependencies — stdlib only.
"""
import re

DEFAULT_EXCLUDED_TITLE_WORDS = (
    "staff", "principal", "distinguished", "lead", "manager", "director",
    "head", "vp", "vice president", "architect",
)
DEFAULT_MAX_YEARS = 8  # postings that require 9+ years are hidden

SUPPORT_TITLE_RE = re.compile(
    r"help\s*desk|service\s*desk|desktop\s*support|technical\s*support|it\s*support|"
    r"customer\s*support|support\s*(engineer|specialist|analyst|technician)|"
    r"\bdba\b|database\s*administrator|system\s*administrator\s*i\b", re.I)

CLEARANCE_RE = re.compile(
    r"security\s*clearance|secret\s*clearance|top\s*secret|\bts\s*/\s*sci\b|"
    r"public\s*trust|clearance\s*(is\s*)?required|active\s*clearance|"
    r"u\.?\s?s\.?\s*citizen(ship)?\s*(is\s*)?required|must\s*be\s*a\s*u\.?\s?s\.?\s*citizen", re.I)

EMPLOYMENT_RE = {
    "contract": re.compile(r"\b(contract(or)?|contract[-\s]to[-\s]hire|c2c|corp[-\s]to[-\s]corp|"
                           r"1099)\b(?!\s*(management|negotiation|review))", re.I),
    "temporary": re.compile(r"\btemporary\b|\btemp\s+(role|position)\b", re.I),
    "part-time": re.compile(r"\bpart[-\s]time\b", re.I),
    "internship": re.compile(r"\bintern(ship)?\b|\bco-?op\b", re.I),
}

# "5+ years", "7-10 years", "at least 9 years", "minimum of 10 yrs", "ten years"
_WORD_NUMS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
              "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15}
_NUM = r"(\d{1,2}|" + "|".join(_WORD_NUMS) + r")"
YEARS_RE = re.compile(
    r"(?:at\s+least|minimum\s+(?:of\s+)?|min\.?\s+)?" + _NUM +
    r"\s*(?:\+|plus)?\s*(?:(?:-|–|to)\s*" + _NUM + r"\s*\+?\s*)?(?:years?|yrs?)\b"
    r"(?:\s+of)?(?:\s+[\w-]+){0,6}?\s+(?:experience|exp\b)", re.I)


def _num(tok):
    tok = tok.lower()
    return int(tok) if tok.isdigit() else _WORD_NUMS.get(tok)


def years_required(text):
    """Smallest 'N years of experience' floor the posting states, or None.

    The smallest floor is used because postings often list a lower bar for the
    core requirement and higher ones for "nice to have" items; hiding a role on
    its highest number would throw away good fits.
    """
    floors = []
    for m in YEARS_RE.finditer(text or ""):
        n = _num(m.group(1))
        if n and 0 < n <= 30:
            floors.append(n)
    return min(floors) if floors else None


def employment_flags(title, text):
    """Non-full-time markers. The title is checked first; the body only for strong phrases."""
    flags = []
    for name, rx in EMPLOYMENT_RE.items():
        if rx.search(title or ""):
            flags.append(name)
    body = (text or "").lower()
    if "contract" not in flags and re.search(
            r"(this is a|employment type:?)\s*(\w+\s+)?(contract|temporary|part[-\s]time)", body):
        flags.append("contract" if "contract" in body else "temporary")
    return flags


def scan_posting(title, text):
    """Flags stored on each job at scrape time."""
    return {
        "years_required": years_required(text),
        "clearance": bool(CLEARANCE_RE.search(text or "") or CLEARANCE_RE.search(title or "")),
        "employment": employment_flags(title, text),
    }


def _title_words(profile):
    raw = profile.get("exclude_title_words")
    if raw is None or raw == "":
        return DEFAULT_EXCLUDED_TITLE_WORDS
    if isinstance(raw, str):
        raw = raw.split(",")
    return tuple(w.strip().lower() for w in raw if w.strip())


def _max_years(profile):
    try:
        return int(profile.get("max_years_required") or DEFAULT_MAX_YEARS)
    except (TypeError, ValueError):
        return DEFAULT_MAX_YEARS


def strict_enabled(profile):
    """Strict filters are on unless the profile turns them off."""
    return str(profile.get("strict_filters", True)).strip().lower() not in ("false", "no", "0", "off")


def reasons(job, profile):
    """Why this job should be hidden under the strict filters ([] = keep)."""
    out = []
    title = job.get("title") or ""
    low = title.lower()
    for word in _title_words(profile):
        if re.search(r"(?<![a-z])" + re.escape(word) + r"(?![a-z])", low):
            out.append(f"title: {word}")
            break
    if SUPPORT_TITLE_RE.search(title):
        out.append("support / admin role")
    yrs = job.get("years_required")
    if isinstance(yrs, int) and yrs > _max_years(profile):
        out.append(f"asks {yrs}+ years")
    if job.get("clearance"):
        out.append("clearance / citizenship")
    for flag in job.get("employment") or []:
        out.append(flag)
    return out


def bucket(reason):
    """Group a hide reason for the dashboard's summary line."""
    if reason.startswith("title:"):
        return "seniority"
    if reason.startswith("asks "):
        return "years of experience"
    if "applications to this company" in reason:
        return "company limit"
    return reason
