"""Score how well a job fits the user's skills.

Given a job (title + summary + category) and the user's skill list, work out
which skills the posting mentions and turn that into a 0–100 match score.
A skill found in the *title* counts for more than one buried in the summary.

Zero dependencies — stdlib only, importable by server.py.
"""
import re

# Number of your skills a posting must name to score 100%. A DevOps posting that
# hits ~10 of your stack is already a strong match; beyond that the extra terms
# are boilerplate, so the score saturates rather than rewarding keyword stuffing.
SATURATION = 10


def parse_skills(raw):
    """Split the free-text skills field into a clean, de-duplicated list."""
    if not raw:
        return []
    parts = re.split(r"[,\n;]+", raw)
    seen, skills = set(), []
    for p in parts:
        s = p.strip().lower()
        if s and s not in seen:
            seen.add(s)
            skills.append(s)
    return skills


def _skill_matcher(skill):
    """Regex that matches `skill` as a whole token, tolerant of +, /, . etc.
    Boundaries are any non-alphanumeric char, so 'go', 'c++', 'ci/cd' and
    'node.js' all match correctly without firing inside 'goal' or 'category'."""
    return re.compile(r"(?<![a-z0-9])" + re.escape(skill) + r"(?![a-z0-9])", re.IGNORECASE)


def score_job(job, skills):
    """Return match fields for one job. `skills` is a list from parse_skills.

    - matched_skills: skills the posting mentions (title or summary/category)
    - match_pct: 0–100, how much of the skill list the posting covers, with a
      bonus weighting for skills that appear in the title itself
    """
    if not skills:
        return {"match_pct": None, "matched_skills": [], "matched": 0, "total": 0}

    title = (job.get("title") or "").lower()
    body = " ".join([
        job.get("title") or "",
        job.get("summary") or "",
        job.get("category") or "",
        " ".join(job.get("tech") or []),  # tech terms mined from the full posting
    ]).lower()

    matched_skills, title_hits = [], 0
    for skill in skills:
        pattern = _skill_matcher(skill)
        if pattern.search(body):
            matched_skills.append(skill)
            if pattern.search(title):
                title_hits += 1

    total = len(skills)
    matched = len(matched_skills)
    # Score on how much of YOUR stack the posting actually calls for, saturating
    # at SATURATION hits. Plain coverage (matched/total) punishes a complete
    # skill list — listing 47 real skills scored worse than listing 8, because no
    # posting names them all. Absolute overlap is the signal that matters.
    title_bonus = min(0.15, 0.05 * title_hits)
    pct = round(min(100, 100 * (min(matched, SATURATION) / SATURATION + title_bonus)))

    return {
        "match_pct": pct,
        "matched_skills": matched_skills,
        "matched": matched,
        "total": total,
    }
