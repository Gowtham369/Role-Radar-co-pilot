"""AI answering agent for job-application screening questions.

Drafts answers to the free-text / experience / "why this company" questions that
applier.py otherwise leaves blank — using Claude (claude-sonnet-5) via the
official Anthropic SDK.

Design principle: it NEVER fabricates. Answers are grounded strictly in the
candidate's saved profile. If a question asks for a fact the profile doesn't
support (exact years with a tech you never listed, salary, sensitive
attestations), the agent declines and leaves the field for the human.

Requirements:
  pip install anthropic
  export ANTHROPIC_API_KEY=sk-ant-...   (then restart server.py so the applier
                                         subprocess inherits it)

If the SDK or key is missing, the agent is simply unavailable and questions are
left blank — the pre-existing, safe behavior.
"""
import datetime
import json
import os
import subprocess
from pathlib import Path

MODEL = "claude-sonnet-5"

BASE = Path(__file__).resolve().parent
USAGE_FILE = BASE / "data" / "usage.json"

# Monthly spend cap for the AI agent (USD). Override with AGENT_MONTHLY_BUDGET_USD.
BUDGET_USD = float(os.environ.get("AGENT_MONTHLY_BUDGET_USD", "5") or "5")

# Per-token pricing (USD). Sonnet 5 has intro pricing through 2026-08-31.
_INTRO_UNTIL = datetime.date(2026, 8, 31)
_PRICING = {"claude-sonnet-5": {"intro": (2 / 1e6, 10 / 1e6), "std": (3 / 1e6, 15 / 1e6)}}


def _rates():
    tier = "intro" if datetime.date.today() <= _INTRO_UNTIL else "std"
    return _PRICING.get(MODEL, {"std": (3 / 1e6, 15 / 1e6)}).get(tier, (3 / 1e6, 15 / 1e6))


def _load_usage():
    """Usage ledger for the current calendar month (auto-resets each month)."""
    month = datetime.date.today().strftime("%Y-%m")
    try:
        data = json.loads(USAGE_FILE.read_text())
    except Exception:
        data = {}
    if data.get("month") != month:
        data = {"month": month, "spent": 0.0, "calls": 0, "alerted": False}
    return data


def _save_usage(data):
    USAGE_FILE.parent.mkdir(exist_ok=True)
    USAGE_FILE.write_text(json.dumps(data, indent=1))


def budget_status():
    d = _load_usage()
    spent = d.get("spent", 0.0)
    return {
        "limit": round(BUDGET_USD, 2),
        "spent": round(spent, 4),
        "remaining": round(max(0.0, BUDGET_USD - spent), 4),
        "calls": d.get("calls", 0),
        "over": spent >= BUDGET_USD,
        "month": d.get("month"),
        "alerted": d.get("alerted", False),
    }


def _alert(spent):
    """Notify the user that the agent hit its monthly budget — a local macOS
    desktop notification (no credentials, no external service)."""
    msg = (f"AI agent hit its ${BUDGET_USD:.0f} monthly budget (spent ${spent:.2f}). "
           f"It's paused until next month; questions are left for you.")
    try:
        subprocess.run(
            ["osascript", "-e",
             f'display notification "{msg}" with title "Role Radar — budget reached" sound name "Basso"'],
            timeout=5, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass
    try:
        with open(BASE / "data" / "agent_alerts.log", "a") as fh:
            fh.write(f"{datetime.datetime.now().isoformat(timespec='seconds')}  "
                     f"budget reached: ${spent:.2f} / ${BUDGET_USD:.2f}\n")
    except Exception:
        pass


def _record_cost(usage):
    """Add one call's real cost to the ledger; fire the alert on the crossing."""
    in_rate, out_rate = _rates()
    cost = ((usage.input_tokens or 0) * in_rate
            + (usage.output_tokens or 0) * out_rate
            + (getattr(usage, "cache_read_input_tokens", 0) or 0) * in_rate * 0.1
            + (getattr(usage, "cache_creation_input_tokens", 0) or 0) * in_rate * 1.25)
    d = _load_usage()
    d["spent"] = d.get("spent", 0.0) + cost
    d["calls"] = d.get("calls", 0) + 1
    crossed = d["spent"] >= BUDGET_USD and not d.get("alerted")
    if crossed:
        d["alerted"] = True
    _save_usage(d)
    if crossed:
        _alert(d["spent"])
    return cost

# Structured-output contract: the model returns exactly this shape.
ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "can_answer": {"type": "boolean"},
        "answer": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["can_answer", "answer", "reason"],
    "additionalProperties": False,
}

SYSTEM_TEMPLATE = """You are helping a job candidate fill out an application form. \
You draft answers to application questions using ONLY the facts in the candidate \
profile below — you are the candidate's careful, honest assistant.

Hard rules (a violation is worse than leaving the question blank):
- NEVER invent, inflate, or guess experience, skills, years, employers, degrees, \
salaries, or credentials. If a fact isn't in the profile, you don't have it.
- If the question asks for something the profile does not support (e.g. exact \
years with a technology the profile never mentions, current salary, references, \
or a legally sensitive attestation), set can_answer=false and leave it for the human.
- Write in the first person, as the candidate. Be concise, specific, and professional.
- For multiple-choice questions, `answer` MUST be exactly one of the options given, \
or can_answer=false if none is truthful.
- `reason` briefly explains why you could or couldn't answer (for the human's log).

Candidate profile:
{context}"""


def _sdk_installed():
    try:
        import anthropic  # noqa: F401
        return True
    except Exception:
        return False


def _has_key():
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


def available():
    """Raw capability: SDK installed AND a credential present."""
    return _sdk_installed() and _has_key()


def enabled():
    """Whether the agent should actually make a call — capable AND within budget."""
    return available() and not budget_status()["over"]


def status():
    """Human-readable readiness, for the profile page."""
    b = budget_status()
    if not _sdk_installed():
        return {"available": False, "model": MODEL, "budget": b,
                "reason": "The `anthropic` package isn't installed. Run: pip install anthropic"}
    if not _has_key():
        return {"available": False, "model": MODEL, "budget": b,
                "reason": "Set the ANTHROPIC_API_KEY environment variable, then restart the server."}
    if b["over"]:
        return {"available": False, "model": MODEL, "budget": b,
                "reason": (f"Monthly ${b['limit']:.0f} budget reached — spent ${b['spent']:.2f}. "
                           f"Agent paused until next month; questions are left for you.")}
    return {"available": True, "model": MODEL, "budget": b,
            "reason": f"Ready — spent ${b['spent']:.2f} of ${b['limit']:.2f} this month."}


def build_context(profile):
    """Assemble the grounding facts the agent is allowed to draw on."""
    lines = []
    name = f"{profile.get('first_name', '')} {profile.get('last_name', '')}".strip()
    if name:
        lines.append(f"Name: {name}")
    for label, key in [
        ("Location", "location"),
        ("LinkedIn", "linkedin"),
        ("Website/GitHub", "website"),
        ("Authorized to work in the US", "work_authorized_us"),
        ("Requires visa sponsorship", "require_sponsorship"),
    ]:
        if profile.get(key):
            lines.append(f"{label}: {profile[key]}")
    if profile.get("skills"):
        lines.append(f"Skills: {profile['skills']}")
    if profile.get("experience_summary"):
        lines.append("Experience / background:\n" + profile["experience_summary"])
    if profile.get("cover_letter"):
        lines.append("Positioning / cover letter:\n" + profile["cover_letter"])
    return "\n".join(lines) if lines else "(no profile details provided)"


def answer_question(question, profile, kind="textarea", options=None, company="", title=""):
    """Draft an answer to one application question.

    Returns {"can_answer": bool, "answer": str, "reason": str}. On any failure
    (no key, SDK error) returns can_answer=False so the caller leaves it blank.
    """
    question = (question or "").strip()
    if not question:
        return {"can_answer": False, "answer": "", "reason": "empty question"}
    if not available():
        return {"can_answer": False, "answer": "", "reason": status()["reason"]}
    if budget_status()["over"]:
        return {"can_answer": False, "answer": "",
                "reason": f"Monthly ${BUDGET_USD:.0f} AI budget reached — left for you to answer."}

    system = [{
        "type": "text",
        "text": SYSTEM_TEMPLATE.format(context=build_context(profile)),
        "cache_control": {"type": "ephemeral"},  # reused across questions in one application
    }]
    parts = [f"Application question: {question}"]
    if title or company:
        parts.append(f"(For the role: {title or 'this role'} at {company or 'this company'})")
    if kind == "select" and options:
        parts.append("This is a multiple-choice question. Your `answer` must be exactly "
                     "one of these options:\n- " + "\n- ".join(options))

    try:
        import anthropic
        client = anthropic.Anthropic()
        resp = client.messages.create(
            model=MODEL,
            max_tokens=1024,                 # answers are short; deliberate cap
            thinking={"type": "disabled"},   # snappy, cheap for constrained Q&A
            system=system,
            messages=[{"role": "user", "content": "\n".join(parts)}],
            output_config={"format": {"type": "json_schema", "schema": ANSWER_SCHEMA}},
        )
        text = next((b.text for b in resp.content if b.type == "text"), "")
        data = json.loads(text)
        _record_cost(resp.usage)  # bill this call against the monthly budget
    except Exception as exc:
        return {"can_answer": False, "answer": "", "reason": f"agent error: {str(exc)[:200]}"}

    answer = (data.get("answer") or "").strip()
    can = bool(data.get("can_answer")) and bool(answer)
    # For selects, only accept an answer that exactly matches a real option.
    if kind == "select" and options and answer not in options:
        can = False
    return {"can_answer": can, "answer": answer, "reason": data.get("reason", "")}
