"""H-1B sponsorship signals for Role Radar.

Two independent checks, both run locally:

1. Employer history (`lookup_many`). Every US employer that files for an H-1B
   or a green card leaves a public record with the Department of Labor (LCA,
   PWD and PERM disclosure files). This module reads a pre-built index of those
   filings (FY2020 onward, ~325k employers, ~8 MB gzipped) and rates each
   employer:

     strong         recent filings plus green card filings, few placed at client sites
     moderate       recent filings, no strong green card evidence
     staffing-shop  most filings place workers at a client's site
     weak           filings exist but are stale or very few
     none           the employer resolved and has no filings at all
     unknown        the name didn't resolve, or no index is installed

   `unknown` is NOT `none`: a brand name ("Stripe") often differs from the
   legal filer ("Stripe, Inc."). Add an `h1b_name` to a company in
   companies.json to pin the exact DOL name when the guess is wrong.

2. Posting text (`posting_stance`). Reads the full job description for an
   explicit "we don't sponsor" (or a citizenship / clearance requirement) and
   for an explicit offer of sponsorship.

Install the index once (and refresh it each quarter with --force):

    python3 sponsors.py install
    python3 sponsors.py check "Datadog" "Stripe"

The lookup never sends a company name anywhere: asking "does X sponsor?"
reveals that you need a visa, so the only network call is the index download.

Ported from the MIT-licensed career-ops h1b-sponsor plugin
(https://github.com/santifer/career-ops, plugins/h1b-sponsor) and its
index publisher (https://github.com/msampath/h1b-sponsor-data, MIT). The
name-matching and tier rules follow plugins/h1b-sponsor/lib/{api,index,tier}.mjs
and the posting phrases follow DEFAULT_VISA_* in scan.mjs. See
THIRD_PARTY_NOTICES.md. Not legal or immigration advice: a tier describes
past filings, not whether a company will sponsor you for a given role.

Zero dependencies — stdlib only.
"""
import argparse
import gzip
import hashlib
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import storage

BASE = Path(__file__).resolve().parent
H1B_DIR = BASE / "data" / "h1b"
INDEX_FILE = H1B_DIR / "index.ndjson.gz"
META_FILE = H1B_DIR / "index.meta.json"
CACHE_FILE = H1B_DIR / "lookups.json"
CACHE_VERSION = 2  # bump when matching rules change, so cached answers re-resolve

# Where the quarterly index is published (GitHub release assets).
INDEX_REPO = "msampath/h1b-sponsor-data"
INDEX_TAG = "index-latest"
POINTER_NAME = "index-latest.json"
RELEASE_HOSTS = {"github.com", "objects.githubusercontent.com",
                 "release-assets.githubusercontent.com"}
MAX_POINTER_BYTES = 4 * 1024
MAX_INDEX_BYTES = 64 * 1024 * 1024
FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
USER_AGENT = "role-radar-h1b/1.0"

# Tiers that mean "this employer really sponsors" for filtering.
SPONSOR_TIERS = ("strong", "moderate")
TIER_ORDER = {"strong": 0, "moderate": 1, "weak": 2, "staffing-shop": 3,
              "unknown": 4, "none": 5}


# ---------------------------------------------------------------- matching

def normalize(name):
    return re.sub(r"[^a-z0-9]+", "", str(name or "").lower())


_SUFFIX_CANON = {"corporation": "corp", "incorporated": "inc",
                 "limited": "ltd", "company": "co"}


def tokens(name):
    """Name -> comparable tokens.

    Runs of one-letter tokens fold into one ("I.B.M." -> "ibm"), a leading
    "the" is dropped, and a trailing long legal form is folded to its short
    form ("Corporation" -> "corp") so the form stays a distinct token.
    """
    raw = [t for t in re.split(r"[^a-z0-9]+", str(name or "").lower()) if t]
    merged, i = [], 0
    while i < len(raw):
        j = i
        while len(raw[j]) == 1 and j + 1 < len(raw) and len(raw[j + 1]) == 1:
            j += 1
        merged.append("".join(raw[i:j + 1]) if j > i else raw[i])
        i = j + 1
    if merged and merged[0] == "the":
        merged = merged[1:]
    if merged and merged[-1] in _SUFFIX_CANON:
        merged[-1] = _SUFFIX_CANON[merged[-1]]
    return merged


# Tokens that only name a legal form, never a different business.
LEGAL_FORMS = {"inc", "llc", "corp", "co", "ltd", "lp", "llp", "pbc", "plc", "pllc",
               "na", "us", "usa", "dba"}


def strict(query_tokens, cand_tokens):
    """The candidate is the query plus legal-form words only ("Coinbase" ~ "Coinbase, Inc.")."""
    n = len(query_tokens)
    return (bool(query_tokens) and cand_tokens[:n] == query_tokens
            and all(t in LEGAL_FORMS for t in cand_tokens[n:]))


def plausible(query_tokens, cand_tokens):
    """One token list is a prefix of the other ("IBM" ~ "IBM Corp", not "Meta" ~ "Metabolic")."""
    if not query_tokens or not cand_tokens:
        return False
    short, long_ = sorted((query_tokens, cand_tokens), key=len)
    return long_[:len(short)] == short


def _num(v):
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return int(n) if n == int(n) else n


def _evidence(rec):
    return (_num(rec.get("filed")) or 0) + (_num(rec.get("pwd")) or 0) + (_num(rec.get("perm")) or 0)


def _rank(rec):
    """Lower sorts first: most filing evidence, then name, then key (the publisher's order)."""
    return (-_evidence(rec), str(rec.get("n", "")), str(rec.get("k", "")))


# ------------------------------------------------------------------- tiers

def classify(profile, year=None):
    """Tier for one employer profile (see the module docstring)."""
    if not profile:
        return "unknown"
    if profile.get("staffing_shop"):
        return "staffing-shop"
    total = profile.get("lcas", 0) + profile.get("pwd", 0) + profile.get("perm", 0)
    if total == 0:
        return "none"
    year = year or datetime.now(timezone.utc).year
    last = profile.get("last_year")
    has_last = isinstance(last, (int, float))
    if (has_last and last < year - 3) or total < 5:
        return "weak"
    share = profile.get("staffing_share")
    share = share if isinstance(share, (int, float)) else 0
    recent = has_last and year - 2 <= last <= year + 1
    if profile.get("does_gc") and recent and share < 0.2:
        return "strong"
    if recent and share < 0.5:
        return "moderate"
    return "weak"


def _profile(rec):
    pwd, perm = _num(rec.get("pwd")) or 0, _num(rec.get("perm")) or 0
    return {
        "employer": str(rec.get("n", "")),
        "lcas": _num(rec.get("filed")) or 0,
        "certified": _num(rec.get("cert")),
        "pwd": pwd,
        "perm": perm,
        "does_gc": rec.get("gc") is True or pwd > 0 or perm > 0,
        "first_year": _num(rec.get("fy")),
        "last_year": _num(rec.get("ly")),
        "staffing_shop": rec.get("sv") is True,
        "staffing_share": rec.get("sh") if isinstance(rec.get("sh"), (int, float)) else None,
    }


# ------------------------------------------------------------------- index

def index_installed():
    return INDEX_FILE.is_file()


def index_digest():
    """sha256 of the installed index (from the sidecar when it still matches the file)."""
    meta = storage.read_json(META_FILE, {}) or {}
    try:
        size = INDEX_FILE.stat().st_size
    except OSError:
        return None
    if SHA256_RE.match(str(meta.get("sha256", ""))) and meta.get("bytes") == size:
        return meta["sha256"]
    h = hashlib.sha256()
    with open(INDEX_FILE, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _records(path=INDEX_FILE):
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue  # a damaged line costs one employer, not the lookup
            if isinstance(rec, dict) and isinstance(rec.get("n"), str) and _num(rec.get("filed")) is not None:
                yield rec


def _scan(names, path=INDEX_FILE):
    """One pass over the index resolving every name at once -> {name: (record, how)}.

    Candidates fall in two bands, and the busiest filer in the better band wins:
      exact  same name once punctuation is dropped, or the name plus legal-form
             words only ("Coinbase" -> "Coinbase, Inc." over a 2-filing "Coinbase")
      loose  one name's words are a prefix of the other's ("Notion" -> "Notion
             Labs, Inc."); right often, wrong sometimes ("Gemini" -> "Gemini
             Consulting"), so it's reported as a guess.
    `how` is "exact", "loose", or None when nothing matched.
    """
    queries = {}
    for name in names:
        q = str(name or "").strip()
        if len(q) >= 2:
            queries[q] = {"norm": normalize(q), "toks": tokens(q), "exact": None, "plaus": None}
    by_norm, by_first = {}, {}
    for q in queries.values():
        by_norm.setdefault(q["norm"], []).append(q)
        if q["toks"]:
            by_first.setdefault(q["toks"][0], []).append(q)

    def better(cur, rec):
        return cur is None or _rank(rec) < _rank(cur)

    for rec in _records(path):
        same = by_norm.get(normalize(rec["n"]), ())
        for q in same:
            if better(q["exact"], rec):
                q["exact"] = rec
        ctoks = tokens(rec["n"])
        if not ctoks:
            continue
        for q in by_first.get(ctoks[0], ()):
            if q in same:
                continue
            if strict(q["toks"], ctoks):
                if better(q["exact"], rec):
                    q["exact"] = rec
            elif plausible(q["toks"], ctoks) and better(q["plaus"], rec):
                q["plaus"] = rec
    out = {}
    for name, q in queries.items():
        if q["exact"] is not None:
            out[name] = (q["exact"], "exact")
        elif q["plaus"] is not None:
            out[name] = (q["plaus"], "loose")
        else:
            out[name] = (None, None)
    return out


def _result(rec, how=None):
    if rec is None:
        return {"tier": "unknown"}
    prof = _profile(rec)
    return {"tier": classify(prof), "employer": prof["employer"], "match": how or "exact",
            "lcas": prof["lcas"], "certified": prof["certified"],
            "green_cards": prof["pwd"] + prof["perm"], "last_year": prof["last_year"]}


def lookup_many(names, use_cache=True):
    """{name: {"tier", "employer", "match", "lcas", "certified", "green_cards", "last_year"}}.

    Every name maps to {"tier": "unknown"} when no index is installed.
    Results are cached per index build, so a refreshed index re-resolves.
    """
    names = sorted({str(n).strip() for n in names if n and str(n).strip()})
    if not index_installed():
        return {n: {"tier": "unknown"} for n in names}
    digest = index_digest()
    with storage.lock_for(CACHE_FILE):
        cache = storage.read_json(CACHE_FILE, {}) if use_cache else {}
        if not isinstance(cache, dict) or cache.get("index") != digest or cache.get("v") != CACHE_VERSION:
            cache = {"index": digest, "v": CACHE_VERSION, "results": {}}
        missing = [n for n in names if n not in cache["results"]]
        if missing:
            for name, (rec, how) in _scan(missing).items():
                cache["results"][name] = _result(rec, how)
            for name in missing:  # names too short to look up
                cache["results"].setdefault(name, {"tier": "unknown"})
            storage.write_json(CACHE_FILE, cache)
        return {n: cache["results"][n] for n in names}


# ----------------------------------------------------------------- install

class _GuardedRedirects(urllib.request.HTTPRedirectHandler):
    """Follow redirects only between GitHub's release hosts, over https."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urllib.parse.urlsplit(newurl)
        if parts.scheme != "https" or parts.hostname not in RELEASE_HOSTS:
            raise urllib.error.URLError(f"refused redirect to {parts.scheme}://{parts.hostname}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_GuardedRedirects)


def _asset_url(name, tag=INDEX_TAG):
    return (f"https://github.com/{INDEX_REPO}/releases/download/"
            f"{urllib.parse.quote(tag, safe='')}/{urllib.parse.quote(name, safe='')}")


def _get(url, timeout):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    return _opener.open(req, timeout=timeout)


def install(force=False, tag=INDEX_TAG, verbose=True):
    """Download the current DOL index, verify its sha256, and move it into place."""
    if index_installed() and not force:
        if verbose:
            print(f"Index already installed at {INDEX_FILE} (use --force to refresh).")
        return False
    with _get(_asset_url(POINTER_NAME, tag), 30) as resp:
        body = resp.read(MAX_POINTER_BYTES + 1)
    if len(body) > MAX_POINTER_BYTES:
        raise RuntimeError("release pointer is implausibly large")
    pointer = json.loads(body.decode("utf-8"))
    filename = str(pointer.get("filename", ""))
    expected = str(pointer.get("sha256", "")).strip().lower()
    if not FILENAME_RE.match(filename) or not SHA256_RE.match(expected):
        raise RuntimeError("release pointer is missing a usable filename or sha256")

    H1B_DIR.mkdir(parents=True, exist_ok=True)
    tmp = H1B_DIR / f".{filename}.part"
    digest, size = hashlib.sha256(), 0
    try:
        with _get(_asset_url(filename, tag), 300) as resp, open(tmp, "wb") as out:
            for chunk in iter(lambda: resp.read(1 << 16), b""):
                size += len(chunk)
                if size > MAX_INDEX_BYTES:
                    raise RuntimeError("index download exceeded the size limit")
                digest.update(chunk)
                out.write(chunk)
        if digest.hexdigest() != expected:
            raise RuntimeError("index sha256 does not match the release pointer")
        tmp.replace(INDEX_FILE)
    finally:
        if tmp.exists():
            tmp.unlink()
    storage.write_json(META_FILE, {
        "sha256": expected, "bytes": size, "version": str(pointer.get("version", ""))[:64],
        "employers": pointer.get("employers"), "source": f"{INDEX_REPO}@{tag}",
        "installed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })
    if verbose:
        print(f"Installed H-1B index {pointer.get('version', '')} "
              f"({size / 1e6:.1f} MB, {pointer.get('employers', '?')} employers) at {INDEX_FILE}")
    return True


def index_info():
    meta = storage.read_json(META_FILE, {}) or {}
    return {"installed": index_installed(), "version": meta.get("version"),
            "installed_at": meta.get("installed_at")}


# ------------------------------------------------------- posting language

_SPONSORSHIP = ["sponsorship", "visa sponsorship", "work visa sponsorship"]
_ANY_SPONSORSHIP = _SPONSORSHIP + ["company sponsorship", "employer sponsorship"]
_NEGS = ["not", "n't", "unable to", "not able to", "not currently able to", "not in a position to"]


def _cross(prefixes, objects):
    return [f"{p} {o}" for p in prefixes for o in objects]


REFUSAL_PHRASES = sorted(set([
    "no visa sponsorship", "no sponsorship", "without sponsorship", "unable to sponsor",
    "not able to sponsor", "cannot sponsor", "do not sponsor", "does not sponsor",
    "not offer sponsorship", "not provide sponsorship", "sponsorship is not available",
    "sponsorship not available", "not offer visa sponsorship",
    *_cross([f"{n} {v}" for n in _NEGS for v in ("offer", "provide", "support")], _SPONSORSHIP),
    *_cross([f"{n} include" for n in _NEGS], ["visa sponsorship", "work visa sponsorship"]),
    *_cross(["authorization that does not require", "authorization that doesn't require",
             "authorisation that does not require", "authorisation that doesn't require",
             "must not require", "must not now or in the future require"], _ANY_SPONSORSHIP),
    *_cross(["without requiring", "without needing", "without the need for"], _ANY_SPONSORSHIP),
    "authorized in the united states without the need for new visa sponsorship",
    "without visa sponsorship", "not eligible for sponsorship", "not eligible for visa sponsorship",
    "ineligible for sponsorship", "ineligible for visa sponsorship",
    "sponsorship is not offered", "sponsorship not offered", "sponsorship is not provided",
    "sponsorship not provided", "sponsorship will not be offered", "sponsorship will not be provided",
    "sponsorship cannot be offered", "sponsorship cannot be provided", "sponsorship is not offer",
    "sponsorship and relocation support are not available",
    "sponsorship and relocation are not available",
    "n't sponsor", "will not sponsor", "not currently sponsor", "not currently able to sponsor",
    "not in a position to sponsor",
]))

# US roles an H-1B holder can't take, even at an employer that sponsors.
CITIZENSHIP_PHRASES = [
    "citizens and permanent residents only", "permanent residents only",
    "u.s. citizenship is required", "us citizenship is required",
    "u.s. citizenship required", "us citizenship required",
    "must be a u.s. citizen", "must be a us citizen", "requires u.s. citizenship",
    "must be u.s. citizen", "must be us citizen",
    "active security clearance", "active secret clearance", "active top secret",
    "ts/sci", "must hold a security clearance", "must have an active clearance",
]

OFFER_PHRASES = [
    "visa sponsorship", "sponsor a visa", "sponsor visas", "will sponsor",
    "sponsorship available", "sponsorship is available", "eligible for sponsorship",
    "provide sponsorship", "offer sponsorship", "immigration support",
    "h-1b", "h1b", "o-1 visa",
]


def _fold(text):
    return re.sub("[‘’ʼ]", "'", (text or "").lower())


def posting_stance(text):
    """What the posting itself says: "refuses", "citizens_only", "offers" or "" (silent).

    Refusals and citizenship requirements are checked before offers, because
    many refusals contain an offer phrase ("we are unable to offer visa sponsorship").
    """
    low = _fold(text)
    if not low.strip():
        return ""
    if any(p in low for p in REFUSAL_PHRASES):
        return "refuses"
    if any(p in low for p in CITIZENSHIP_PHRASES):
        return "citizens_only"
    if any(p in low for p in OFFER_PHRASES):
        return "offers"
    return ""


# --------------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_install = sub.add_parser("install", help="download the DOL index")
    p_install.add_argument("--force", action="store_true", help="replace an installed index")
    p_check = sub.add_parser("check", help="look up one or more employers")
    p_check.add_argument("names", nargs="+")
    args = ap.parse_args(argv)

    if args.cmd == "install":
        install(force=args.force)
        return 0
    if not index_installed():
        print("No H-1B index installed. Run: python3 sponsors.py install", file=sys.stderr)
        return 1
    for name, res in lookup_many(args.names, use_cache=False).items():
        if res["tier"] == "unknown":
            print(f"{name}: unknown (no matching DOL employer; try the legal name)")
        else:
            guess = " (best guess — pin h1b_name if wrong)" if res.get("match") == "loose" else ""
            print(f"{name}: {res['tier']} — {res['employer']}{guess}, {res['lcas']} LCAs, "
                  f"{res['green_cards']} green card filings, last filed {res['last_year']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
