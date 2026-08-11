"""Probe candidate ATS slugs and write the ones that actually resolve.

companies.json is the ceiling on everything the dashboard can ever show, and a
wrong slug fails silently — the board just returns nothing and the company
quietly disappears from your search. This script probes each candidate against
all three ATS providers, keeps the ones that answer, and reports how many roles
in our tracked categories each one currently has open.

Candidates are US tech employers that file H-1B petitions in volume (the pool a
transfer candidate can realistically target). Sponsorship is still verified
per-posting by scraper.classify_sponsorship and per-company via H1BGrader —
this list only decides whose board gets read at all.

Run:  python3 tools/discover_companies.py            # probe + write companies.json
      python3 tools/discover_companies.py --dry-run  # probe + report only
"""
import argparse
import concurrent.futures
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import scraper  # noqa: E402  (needs BASE on the path)

OUT_FILE = BASE / "companies.json"
TIMEOUT = 20
HEADERS = {"User-Agent": "job-dashboard/1.0 (personal job-search tool)"}

# slug -> display name. Probed against greenhouse, lever, and ashby; whichever
# provider answers wins. Slugs that resolve nowhere are dropped with a warning.
CANDIDATES = {
    # --- infrastructure / cloud / data platforms (heavy DevOps + SRE hiring) ---
    "datadog": "Datadog", "cloudflare": "Cloudflare", "gitlab": "GitLab",
    "databricks": "Databricks", "mongodb": "MongoDB", "elastic": "Elastic",
    "confluent": "Confluent", "hashicorp": "HashiCorp", "snowflake": "Snowflake",
    "cockroachlabs": "Cockroach Labs", "redis": "Redis", "grafanalabs": "Grafana Labs",
    "dbtlabs": "dbt Labs", "fivetran": "Fivetran", "airbyte": "Airbyte",
    "starburst": "Starburst", "clickhouse": "ClickHouse", "timescale": "Timescale",
    "neo4j": "Neo4j", "couchbase": "Couchbase", "influxdata": "InfluxData",
    "pineconeio": "Pinecone", "weaviate": "Weaviate", "temporaltechnologies": "Temporal",
    "vercel": "Vercel", "netlify": "Netlify", "digitalocean": "DigitalOcean",
    "equinix": "Equinix", "akamai": "Akamai", "fastly": "Fastly",
    "puppet": "Puppet", "chef": "Chef", "circleci": "CircleCI",
    "jfrog": "JFrog", "sonarsource": "SonarSource", "harness": "Harness",
    "pagerduty": "PagerDuty", "sumologic": "Sumo Logic", "newrelic": "New Relic",
    "dynatrace": "Dynatrace", "splunk": "Splunk", "chronosphere": "Chronosphere",
    "honeycombio": "Honeycomb", "lacework": "Lacework", 
    "snyk": "Snyk", 

    # --- large / late-stage product companies ---
    "stripe": "Stripe", "airbnb": "Airbnb", "dropbox": "Dropbox", "reddit": "Reddit",
    "coinbase": "Coinbase", "robinhood": "Robinhood", "instacart": "Instacart",
    "figma": "Figma", "duolingo": "Duolingo", "anthropic": "Anthropic",
    "okta": "Okta", "twilio": "Twilio", "asana": "Asana", 
    "discord": "Discord", "affirm": "Affirm", "gusto": "Gusto", "samsara": "Samsara",
    "pinterest": "Pinterest", "lyft": "Lyft", "brex": "Brex", "chime": "Chime",
    "sofi": "SoFi", "roblox": "Roblox", "flexport": "Flexport", "airtable": "Airtable",
    "faire": "Faire", "upstart": "Upstart", "marqeta": "Marqeta", "mixpanel": "Mixpanel",
    "webflow": "Webflow", "calendly": "Calendly", "squarespace": "Squarespace",
    "peloton": "Peloton", "gemini": "Gemini", 
    "unity": "Unity", "twitch": "Twitch", "yelp": "Yelp", "zillow": "Zillow",
    "wayfair": "Wayfair", "etsy": "Etsy", "shopify": "Shopify", "atlassian": "Atlassian",
    "salesforce": "Salesforce", "workday": "Workday", "zendesk": "Zendesk",
    "docusign": "DocuSign", "smartsheet": "Smartsheet",
    "segment": "Segment", "amplitude": "Amplitude", "braze": "Braze",
    "klaviyo": "Klaviyo", "attentivemobile": "Attentive", "iterable": "Iterable",
    "gong": "Gong", "outreach": "Outreach", "clari": "Clari",
    "benchling": "Benchling", "tempus": "Tempus", "verily": "Verily",
    "carta": "Carta", "plaid": "Plaid", "ramp": "Ramp", "mercury": "Mercury",
    "checkr": "Checkr", "verkada": "Verkada", "rippling": "Rippling",
    "remotecom": "Remote", "justworks": "Justworks",

    # --- AI / ML labs and infra ---
    "openai": "OpenAI", "scaleai": "Scale AI", 
    "cohere": "Cohere", "runwayml": "Runway", 
    "modal": "Modal", "baseten": "Baseten", 
    "anyscale": "Anyscale", "weightsandbiases": "Weights & Biases",
    "labelbox": "Labelbox", "abridge": "Abridge", "harvey": "Harvey",
    "sierra": "Sierra", "decagon": "Decagon", "cursor": "Cursor",
    "replit": "Replit", "codeium": "Codeium",

    # --- fintech / marketplaces / other steady sponsors ---
    "block": "Block", "paypal": "PayPal", "adyen": "Adyen", "wise": "Wise",
    "nubank": "Nubank", "betterment": "Betterment", "wealthfront": "Wealthfront",
    "circle": "Circle", "anchorage": "Anchorage Digital",
    "palantir": "Palantir", "spotify": "Spotify", "notion": "Notion",
    "linear": "Linear", "vanta": "Vanta", "supabase": "Supabase",
    "posthog": "PostHog", "watershed": "Watershed",
    "sardine": "Sardine", "zip": "Zip", "linkedin": "LinkedIn",
    "nvidia": "NVIDIA", "cruise": "Cruise", "waymo": "Waymo", "rivian": "Rivian",
    "lucidmotors": "Lucid Motors", "zoox": "Zoox", "nuro": "Nuro",
    "appliedintuition": "Applied Intuition", "anduril": "Anduril",

    # --- non-obvious slugs (the plain company name resolves to nothing) ---
    "doordashusa": "DoorDash", "hubspotjobs": "HubSpot", "wizinc": "Wiz",
    "perplexity": "Perplexity", "togetherai": "Together AI",
    "sourcegraph91": "Sourcegraph", "boxinc": "Box", "crusoe": "Crusoe",
}

PROBES = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{slug}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{slug}",
}


def count_jobs(provider, payload):
    """Total postings, and how many fall in our tracked role categories."""
    if provider == "greenhouse":
        items = payload.get("jobs", [])
        titles = [j.get("title", "") for j in items]
    elif provider == "lever":
        items = payload if isinstance(payload, list) else []
        titles = [j.get("text", "") for j in items]
    else:
        items = payload.get("jobs", [])
        titles = [j.get("title", "") for j in items]
    tracked = sum(1 for t in titles if scraper.categorize(t))
    return len(titles), tracked


def probe(slug, name):
    """Return (provider, total, tracked) for the first provider that answers."""
    for provider, template in PROBES.items():
        req = urllib.request.Request(template.format(slug=slug), headers=HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except Exception:
            continue
        total, tracked = count_jobs(provider, payload)
        # An empty board is indistinguishable from a wrong slug; skip either way.
        if total == 0:
            continue
        return provider, total, tracked
    return None, 0, 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="report without writing companies.json")
    args = ap.parse_args()

    resolved = {"greenhouse": [], "lever": [], "ashby": []}
    dead = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        futures = {pool.submit(probe, slug, name): (slug, name)
                   for slug, name in CANDIDATES.items()}
        for fut in concurrent.futures.as_completed(futures):
            slug, name = futures[fut]
            provider, total, tracked = fut.result()
            if not provider:
                dead.append(slug)
                continue
            resolved[provider].append({"slug": slug, "name": name, "_tracked": tracked})
            print(f"  ok   {name:<22} {provider:<11} {total:>4} open, {tracked:>3} in-scope")

    for provider in resolved:
        resolved[provider].sort(key=lambda c: -c["_tracked"])

    live = sum(len(v) for v in resolved.values())
    in_scope = sum(c["_tracked"] for v in resolved.values() for c in v)
    print(f"\n{live} boards resolved, {len(dead)} dead slugs dropped")
    print(f"{in_scope} DevOps/Data/AI/SRE roles currently open across them")
    if dead:
        print(f"dropped: {', '.join(sorted(dead))}")

    if args.dry_run:
        print("\n--dry-run: companies.json not written")
        return 0

    out = {p: [{"slug": c["slug"], "name": c["name"]} for c in lst]
           for p, lst in resolved.items() if lst}
    OUT_FILE.write_text(json.dumps(out, indent=1))
    print(f"\nWrote {OUT_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
