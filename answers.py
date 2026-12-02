"""Answer bank: your own answers to screening questions, saved once and reused.

Application forms keep asking the same things (expected salary, which countries
you can work in, GitHub profile, relatives at the company, notice period). Each
answer you save here is filled in automatically the next time a form asks a
question that matches it.

- An exact match (same question once punctuation, "required" and case are
  ignored) counts like a profile field.
- A close match (most of the same words) is filled too, but the application is
  held for your review, the same as an AI-drafted answer, because the wording
  may differ in a way that matters.

Answers live in data/answers.json, which is git-ignored. Manage them from the
Profile page, or on the command line:

    python3 answers.py add "What is your expected salary?" "130000-250000"
    python3 answers.py list
    python3 answers.py remove "What is your expected salary?"

Zero dependencies — stdlib only.
"""
import argparse
import re
from datetime import datetime, timezone
from pathlib import Path

import storage

BASE = Path(__file__).resolve().parent
ANSWERS_FILE = BASE / "data" / "answers.json"

CLOSE_MATCH = 0.75  # share of words two questions must have in common
_FILLER = {"please", "the", "a", "an", "your", "you", "do", "are", "is", "of", "to", "in",
           "what", "required", "optional", "select", "one", "enter", "if", "any", "for"}


def normalize(question):
    q = str(question or "").lower()
    q = re.sub(r"\(required\)|\(optional\)|\*", " ", q)
    return re.sub(r"[^a-z0-9]+", " ", q).strip()


def _words(question):
    return {w for w in normalize(question).split() if w not in _FILLER and len(w) > 1}


def similarity(a, b):
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def load():
    items = storage.read_json(ANSWERS_FILE, [])
    return [i for i in items if isinstance(i, dict) and i.get("question")] \
        if isinstance(items, list) else []


def save(question, answer):
    """Add or replace the answer for one question."""
    question, answer = str(question).strip()[:500], str(answer).strip()[:5000]
    if not question or not answer:
        raise ValueError("question and answer are both required")
    key = normalize(question)
    with storage.lock_for(ANSWERS_FILE):
        items = [i for i in load() if normalize(i["question"]) != key]
        items.append({"question": question, "answer": answer,
                      "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        storage.write_json(ANSWERS_FILE, items)
        return items


def remove(question):
    key = normalize(question)
    with storage.lock_for(ANSWERS_FILE):
        items = [i for i in load() if normalize(i["question"]) != key]
        storage.write_json(ANSWERS_FILE, items)
        return items


def _pick_option(answer, options):
    """The form option that matches a saved answer, or None."""
    low = answer.strip().lower()
    for opt in options:
        if opt.strip().lower() == low:
            return opt
    for opt in options:  # "Yes" saved, option reads "Yes, I am"
        o = opt.strip().lower()
        if o.startswith(low) or low.startswith(o):
            return opt
    return None


def lookup(question, options=None, items=None):
    """Best saved answer for a form question.

    Returns {"answer", "exact", "saved_question"} or None. With `options`
    (a dropdown), the answer is the option text to select, and a saved answer
    that matches no option is ignored.
    """
    items = load() if items is None else items
    key = normalize(question)
    best, best_score = None, 0.0
    for item in items:
        if normalize(item["question"]) == key:
            best, best_score = item, 1.0
            break
        score = similarity(question, item["question"])
        if score > best_score:
            best, best_score = item, score
    if best is None or best_score < CLOSE_MATCH:
        return None
    answer = best["answer"]
    if options:
        answer = _pick_option(answer, options)
        if answer is None:
            return None
    return {"answer": answer, "exact": best_score == 1.0, "saved_question": best["question"]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add")
    add.add_argument("question")
    add.add_argument("answer")
    rm = sub.add_parser("remove")
    rm.add_argument("question")
    sub.add_parser("list")
    args = ap.parse_args(argv)
    if args.cmd == "add":
        save(args.question, args.answer)
        print("Saved.")
    elif args.cmd == "remove":
        remove(args.question)
        print("Removed.")
    else:
        for item in load():
            print(f"- {item['question']}\n    {item['answer']}")


if __name__ == "__main__":
    main()
