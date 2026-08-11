"""Pull open roles from public ATS job-board APIs (Greenhouse, Lever, Ashby),
keep the ones matching the tracked role categories, and write data/jobs.json.

Zero dependencies — stdlib only. Run directly:  python3 scraper.py
"""
import concurrent.futures
import html
import json
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA_FILE = BASE / "data" / "jobs.json"
COMPANIES_FILE = BASE / "companies.json"

TIMEOUT = 20
HEADERS = {"User-Agent": "job-dashboard/1.0 (personal job-search tool)"}

# category name -> title patterns (matched case-insensitively against the job title).
# Order matters: the first category whose pattern matches wins, so the more
# specific role families (AI, Data) are checked before the broader DevOps net.
CATEGORIES = {
    "AI Engineer": [
        r"\bai engineer",
        r"artificial intelligence engineer",
        r"machine learning engineer",
        r"\bml engineer",
        r"\bmlops\b",
        r"generative ai engineer",
        r"\bgenai engineer",
    ],
    "Data Engineer": [r"\bdata engineer", r"\bdata platform engineer", r"analytics engineer"],
    "Site Reliability Engineer": [r"site reliability", r"\bsre\b"],
    "DevOps Engineer": [
        r"\bdev\s*ops\b",
        r"platform engineer",
        r"infrastructure engineer",
        r"\binfra engineer",
        r"cloud engineer",
        r"cloud infrastructure",
        r"\bci/cd\b",
    ],
}
COMPILED = {
    cat: [re.compile(p, re.IGNORECASE) for p in pats] for cat, pats in CATEGORIES.items()
}

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL",
    "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT",
    "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI",
    "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC",
}
US_CITY_HINTS = {
    "san francisco", "new york", "nyc", "seattle", "austin", "boston", "chicago",
    "denver", "atlanta", "los angeles", "mountain view", "palo alto", "menlo park",
    "san jose", "sunnyvale", "santa clara", "washington", "miami", "portland",
    "san diego", "salt lake city", "raleigh", "durham", "phoenix", "dallas",
    "houston", "philadelphia", "minneapolis", "pittsburgh", "nashville", "boulder",
    "bellevue", "redmond", "cambridge", "brooklyn", "oakland", "irvine",
}
STATE_ABBREV_RE = re.compile(r"(?:,|\b)\s*(" + "|".join(US_STATES) + r")\b\.?(?:\s|,|$|\))")


def categorize(title):
    for cat, pats in COMPILED.items():
        if any(p.search(title) for p in pats):
            return cat
    return None


def is_us_location(loc):
    if not loc:
        return False
    low = loc.lower()
    if any(k in low for k in ("united states", "usa", "u.s.", "us-remote", "remote - us",
                              "remote (us)", "remote, us", "us remote", "north america")):
        return True
    if re.search(r"\((?:us|usa)\)|,\s*(?:us|usa)\s*$", low):
        return True
    if STATE_ABBREV_RE.search(loc):
        return True
    return any(city in low for city in US_CITY_HINTS)


def strip_html(text):
    text = html.unescape(text or "")
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


# Curated tech vocabulary spanning DevOps / Data / AI. The scraper scans each
# full job description for these terms and stores the hits (job["tech"]), so
# match scoring has the real stack to compare against — not just the intro blurb.
# Aliases (left) are normalized to a canonical term (right).
TECH_ALIASES = {
    "k8s": "kubernetes", "golang": "go", "postgresql": "postgres",
    "gh actions": "github actions", "sklearn": "scikit-learn", "tf": "terraform",
    "gcp": "google cloud", "vertexai": "vertex ai",
}
TECH_TERMS = [
    # DevOps / cloud / infra
    "kubernetes", "k8s", "docker", "terraform", "ansible", "pulumi", "packer",
    "aws", "azure", "google cloud", "gcp", "ci/cd", "jenkins", "gitlab",
    "github actions", "circleci", "argocd", "helm", "istio", "linkerd",
    "prometheus", "grafana", "datadog", "pagerduty", "splunk", "cloudformation",
    "vault", "consul", "nomad", "linux", "bash", "nginx", "envoy", "opentelemetry",
    # Data
    "spark", "airflow", "dbt", "snowflake", "databricks", "hadoop", "hive",
    "presto", "trino", "flink", "kafka", "kinesis", "redshift", "bigquery",
    "delta lake", "iceberg", "dagster", "luigi", "etl", "elt", "glue",
    "pandas", "postgres", "postgresql", "mysql", "mongodb", "cassandra",
    "dynamodb", "redis", "elasticsearch", "clickhouse",
    # AI / ML
    "pytorch", "tensorflow", "keras", "scikit-learn", "sklearn", "huggingface",
    "transformers", "llm", "langchain", "llamaindex", "rag", "nlp", "cuda",
    "mlflow", "kubeflow", "sagemaker", "vertex ai", "ray", "jax", "numpy",
    "xgboost", "lightgbm", "opencv", "computer vision", "diffusion",
    # Languages
    "python", "go", "golang", "java", "scala", "rust", "c++", "javascript",
    "typescript", "ruby", "sql", "graphql", "grpc", "protobuf",
]
_TECH_MATCHERS = [
    (t, re.compile(r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])", re.IGNORECASE))
    for t in TECH_TERMS
]


def extract_tech(text):
    """Return the canonical tech terms mentioned anywhere in `text`."""
    low = (text or "").lower()
    found = []
    for term, matcher in _TECH_MATCHERS:
        if matcher.search(low):
            found.append(TECH_ALIASES.get(term, term))
    # De-duplicate after alias normalization, preserving order.
    seen, out = set(), []
    for t in found:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


# --- Visa sponsorship classification -------------------------------------
# Postings are scanned for sponsorship language while the full description is
# still in hand (the stored summary is truncated, so this cannot be done later).
# Each job gets sponsorship = "excluded" | "offered" | "unknown".
#
# "excluded" is a hard no for a candidate needing an H-1B transfer: the posting
# either rules out sponsorship, restricts to citizens/green-card holders, or
# requires a security clearance (which an H-1B holder cannot obtain).

# The word "sponsor" alone is not evidence: postings carry anti-recruiting-scam
# boilerplate ("these agencies are not authorized, encouraged, or sponsored by
# us") that reads as a refusal to sponsor a visa. So sponsor-verb patterns only
# count inside a sentence that also carries an immigration signal.
SPONSOR_CONTEXT_RE = re.compile(
    r"\b(?:visas?|immigration|h-?1b|opt\b|ead\b|green\s+card|permanent\s+resident\w*"
    r"|work\s+authoriz\w+|employment\s+authoriz\w+|sponsorship)\b", re.IGNORECASE)

# Refusals to sponsor. Gated by SPONSOR_CONTEXT_RE.
SPONSOR_EXCLUDE_PATTERNS = [
    r"\b(?:not|unable|cannot|can'?t|won'?t|do(?:es)?\s+not|will\s+not)\b[^.]{0,40}\bsponsor",
    r"\bno\b[^.]{0,20}\b(?:visa\s+)?sponsorship",
    r"\bwithout\b[^.]{0,30}\bsponsorship",
    r"\bsponsorship\b[^.]{0,40}\b(?:not\s+available|unavailable|not\s+(?:being\s+)?(?:offered|provided))",
    r"\bnot\s+eligible\s+for\b[^.]{0,40}\b(?:immigration|visa|sponsor)",
    r"\bwork\s+authoriz\w+[^.]{0,60}\bwithout\b[^.]{0,30}\bsponsor",
]
# Citizenship and clearance bars. Specific enough to stand without the gate:
# an H-1B holder is neither a citizen nor clearance-eligible.
SPONSOR_HARD_BAR_PATTERNS = [
    r"\bu\.?s\.?\s+citizens?\s+only\b",
    r"\bmust\s+be\s+a\s+u\.?s\.?\s+citizen",
    r"\bu\.?s\.?\s+citizenship\s+(?:is\s+)?required",
    r"\bcitizens?\s+or\s+(?:lawful\s+)?permanent\s+residents?\b",
    r"\bgreen\s+card\s+holders?\s+only\b",
    r"\b(?:security|government)\s+clearance\b",
    r"\bts/sci\b",
    r"\bactive\s+(?:secret|top\s+secret)\b",
    r"\bpublic\s+trust\s+clearance\b",
    r"\bitar\b",
]

# Government-line roles, matched against the TITLE only.
#
# These rarely say "clearance" anywhere in the description -- Palantir's "SRE -
# US Government" and Okta's "Staff SRE (FedRAMP)" read as ordinary postings --
# but FedRAMP and federal delivery work gate on U.S. Person status at minimum,
# which an H-1B holder cannot satisfy. Title-scoped on purpose: a passing mention
# of government customers in a company blurb is not a restriction, whereas a
# government designation in the title is the role's whole identity.
GOV_LINE_TITLE_PATTERNS = [
    r"\bfedramp\b",
    r"\bfederal\b",
    r"\bgovcloud\b",
    r"\bu\.?s\.?\s+government\b",
    r"\bpublic\s+sector\b",
    r"\bdod\b",
    r"\bnational\s+security\b",
]
_GOV_LINE_TITLE = [re.compile(p, re.IGNORECASE) for p in GOV_LINE_TITLE_PATTERNS]
# Affirmative sponsorship. Also gated.
SPONSOR_OFFER_PATTERNS = [
    r"\b(?:will|do|does|can|happy\s+to|able\s+to)\b[^.]{0,30}\bsponsor",
    r"\bvisa\s+sponsorship\b[^.]{0,30}\b(?:available|provided|offered|support)",
    r"\bsponsorship\s+(?:is\s+)?(?:available|provided|offered)",
    r"\b(?:we|company)\b[^.]{0,20}\bsponsor\w*\b[^.]{0,30}\bvisa",
    r"\bimmigration\s+support\b",
    r"\bh-?1b\s+(?:transfer|sponsorship|visa)\b",
    r"\brelocation\s+and\s+visa\s+support\b",
]
_SPONSOR_EXCLUDE = [re.compile(p, re.IGNORECASE) for p in SPONSOR_EXCLUDE_PATTERNS]
_SPONSOR_HARD_BAR = [re.compile(p, re.IGNORECASE) for p in SPONSOR_HARD_BAR_PATTERNS]
_SPONSOR_OFFER = [re.compile(p, re.IGNORECASE) for p in SPONSOR_OFFER_PATTERNS]

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?;])\s+|\n+")

# Periods inside abbreviations would otherwise split "U.S. Citizens only." into
# two fragments and hide the match. Normalized away before sentence splitting.
_ABBREVIATIONS = [
    (re.compile(r"\bU\.\s?S\.\s?A\.", re.IGNORECASE), "USA"),
    (re.compile(r"\bU\.\s?S\.", re.IGNORECASE), "US"),
    (re.compile(r"\b(e\.g|i\.e|etc|vs|approx|Inc|Ltd|Corp|Co|Dr|Mr|Ms|Mrs|Jr|Sr|St)\.",
                re.IGNORECASE), r"\1"),
]


def _normalize(text):
    for pattern, replacement in _ABBREVIATIONS:
        text = pattern.sub(replacement, text)
    return text


def _scan(sentences, patterns, gated):
    """First matching phrase across `sentences`, or None.

    `gated` patterns only count in a sentence that also carries an immigration
    signal — that is what keeps recruiting-scam boilerplate out of the results.
    """
    for sentence in sentences:
        if gated and not SPONSOR_CONTEXT_RE.search(sentence):
            continue
        for pattern in patterns:
            m = pattern.search(sentence)
            if m:
                return m.group(0).strip()
    return None


def classify_sponsorship(text, title=""):
    """Return ("excluded" | "offered" | "unknown", [matched phrases]).

    An explicit exclusion outranks an offer: postings often advertise general
    immigration support in boilerplate and then rule it out for this specific
    role, and for a candidate who needs a transfer the false negative (missing a
    real opening) is far cheaper than the false positive (a wasted application).
    """
    body = _normalize(re.sub(r"[ \t]+", " ", (text or "")))
    sentences = [s for s in _SENTENCE_SPLIT_RE.split(body) if s.strip()]

    gov = next((m.group(0).strip() for p in _GOV_LINE_TITLE
                for m in [p.search(title or "")] if m), None)
    hits = [h for h in (gov,
                        _scan(sentences, _SPONSOR_HARD_BAR, gated=False),
                        _scan(sentences, _SPONSOR_EXCLUDE, gated=True)) if h]
    if hits:
        return "excluded", hits
    offer = _scan(sentences, _SPONSOR_OFFER, gated=True)
    if offer:
        return "offered", [offer]
    return "unknown", []


def summarize(text, limit=240):
    text = strip_html(text)
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut + "…"


def fetch_json(url):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_greenhouse(company):
    url = f"https://boards-api.greenhouse.io/v1/boards/{company['slug']}/jobs?content=true"
    jobs = []
    for j in fetch_json(url).get("jobs", []):
        cat = categorize(j.get("title", ""))
        if not cat:
            continue
        content = j.get("content", "")
        full = j["title"] + " " + strip_html(content)
        sponsorship, sponsor_hits = classify_sponsorship(full, j["title"])
        jobs.append({
            "title": j["title"],
            "company": company["name"],
            "category": cat,
            "location": (j.get("location") or {}).get("name", ""),
            "url": j.get("absolute_url", ""),
            "summary": summarize(content),
            "tech": extract_tech(full),
            "sponsorship": sponsorship,
            "sponsor_hits": sponsor_hits,
            "posted_at": (j.get("first_published") or j.get("updated_at") or "")[:10],
            "source": "greenhouse",
        })
    return jobs


def fetch_lever(company):
    url = f"https://api.lever.co/v0/postings/{company['slug']}?mode=json"
    jobs = []
    for j in fetch_json(url):
        cat = categorize(j.get("text", ""))
        if not cat:
            continue
        loc = (j.get("categories") or {}).get("location") or ""
        country = j.get("country") or ""
        if country and country not in loc:
            loc = f"{loc} ({country})" if loc else country
        posted = j.get("createdAt")
        desc = j.get("descriptionPlain", "")
        full = j["text"] + " " + desc
        sponsorship, sponsor_hits = classify_sponsorship(full, j["text"])
        jobs.append({
            "title": j["text"],
            "company": company["name"],
            "category": cat,
            "location": loc,
            "url": j.get("hostedUrl", ""),
            "summary": summarize(desc),
            "tech": extract_tech(full),
            "sponsorship": sponsorship,
            "sponsor_hits": sponsor_hits,
            "posted_at": datetime.fromtimestamp(posted / 1000, tz=timezone.utc).date().isoformat() if posted else "",
            "source": "lever",
        })
    return jobs


def fetch_ashby(company):
    url = f"https://api.ashbyhq.com/posting-api/job-board/{company['slug']}"
    jobs = []
    for j in fetch_json(url).get("jobs", []):
        if not j.get("isListed", True):
            continue
        cat = categorize(j.get("title", ""))
        if not cat:
            continue
        locs = [j.get("location") or ""]
        locs += [s.get("location", "") for s in j.get("secondaryLocations") or []]
        if j.get("isRemote") and not any("remote" in l.lower() for l in locs if l):
            locs.append("Remote")
        desc = j.get("descriptionPlain", "")
        full = j["title"] + " " + desc
        sponsorship, sponsor_hits = classify_sponsorship(full, j["title"])
        jobs.append({
            "title": j["title"],
            "company": company["name"],
            "category": cat,
            "location": "; ".join(l for l in locs if l),
            "url": j.get("jobUrl", ""),
            "summary": summarize(desc),
            "tech": extract_tech(full),
            "sponsorship": sponsorship,
            "sponsor_hits": sponsor_hits,
            "posted_at": (j.get("publishedAt") or "")[:10],
            "source": "ashby",
        })
    return jobs


FETCHERS = {"greenhouse": fetch_greenhouse, "lever": fetch_lever, "ashby": fetch_ashby}


def fetch_remotive():
    """Pull remote roles from Remotive's free public API (no key required).
    Covers the software-dev bucket, filtered to our tracked role categories."""
    url = "https://remotive.com/api/remote-jobs?category=software-dev"
    jobs = []
    for j in fetch_json(url).get("jobs", []):
        cat = categorize(j.get("title", ""))
        if not cat:
            continue
        desc = strip_html(j.get("description", ""))
        full = j.get("title", "") + " " + desc
        sponsorship, sponsor_hits = classify_sponsorship(full, j.get("title", ""))
        jobs.append({
            "title": j.get("title", ""),
            "company": j.get("company_name", "") or "Remotive",
            "category": cat,
            "location": j.get("candidate_required_location", "") or "Remote",
            "url": j.get("url", ""),
            "summary": summarize(desc),
            "tech": extract_tech(full),
            "sponsorship": sponsorship,
            "sponsor_hits": sponsor_hits,
            "posted_at": (j.get("publication_date") or "")[:10],
            "source": "remotive",
        })
    return jobs


def scrape(verbose=True):
    companies = json.loads(COMPANIES_FILE.read_text())
    tasks = [(src, c) for src, lst in companies.items() for c in lst]
    all_jobs, errors = [], []

    def run(task):
        src, comp = task
        return comp, FETCHERS[src](comp)

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        futures = {pool.submit(run, t): t for t in tasks}
        for fut in concurrent.futures.as_completed(futures):
            src, comp = futures[fut]
            try:
                _, jobs = fut.result()
                all_jobs.extend(jobs)
                if verbose:
                    print(f"  ok   {comp['name']:<14} ({src}): {len(jobs)} matching roles")
            except Exception as exc:
                errors.append(f"{comp['name']} ({src}): {exc}")
                if verbose:
                    print(f"  FAIL {comp['name']:<14} ({src}): {exc}", file=sys.stderr)

    # Aggregator feed (Remotive) — remote roles across many companies.
    try:
        remotive = fetch_remotive()
        all_jobs.extend(remotive)
        if verbose:
            print(f"  ok   {'Remotive':<14} (remotive): {len(remotive)} matching roles")
    except Exception as exc:
        errors.append(f"Remotive (remotive): {exc}")
        if verbose:
            print(f"  FAIL {'Remotive':<14} (remotive): {exc}", file=sys.stderr)

    # De-duplicate by URL (an aggregator can surface a role a board also lists).
    seen, deduped = set(), []
    for job in all_jobs:
        u = job.get("url", "")
        if u and u in seen:
            continue
        seen.add(u)
        deduped.append(job)
    all_jobs = deduped

    for job in all_jobs:
        job["is_us"] = is_us_location(job["location"])

    all_jobs.sort(key=lambda j: (j["posted_at"] or ""), reverse=True)
    DATA_FILE.parent.mkdir(exist_ok=True)
    DATA_FILE.write_text(json.dumps({
        "last_updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "errors": errors,
        "jobs": all_jobs,
    }, indent=1))
    if verbose:
        print(f"\nSaved {len(all_jobs)} jobs to {DATA_FILE} ({len(errors)} boards failed)")
    return all_jobs, errors


if __name__ == "__main__":
    scrape()
