"""Regression tests for the visa-sponsorship classifier.

Run:  python3 test_sponsorship.py

The classifier gates every job before it reaches the dashboard, so a regression
here silently reintroduces roles that cannot sponsor an H-1B transfer. Phrasings
below are taken from real Greenhouse / Lever / Ashby postings.
"""
import sys

from scraper import classify_sponsorship

CASES = [
    # --- explicit refusals to sponsor ---
    ("We are unable to sponsor or take over sponsorship of an employment visa at this time.", "excluded"),
    ("This position is not eligible for immigration sponsorship.", "excluded"),
    ("Applicants must be authorized to work in the US without sponsorship.", "excluded"),
    ("No visa sponsorship is available for this role.", "excluded"),
    ("We do not sponsor employment visas.", "excluded"),
    ("The company will not sponsor applicants for work visas.", "excluded"),
    ("Sponsorship is not available for this opening.", "excluded"),
    ("Please note we can't sponsor visas for this position.", "excluded"),
    # --- citizenship / immigration-status restrictions ---
    ("U.S. Citizens only.", "excluded"),
    ("Must be a US citizen due to federal contract requirements.", "excluded"),
    ("U.S. citizenship is required for this role.", "excluded"),
    ("Candidates must be citizens or permanent residents.", "excluded"),
    ("Open to green card holders only.", "excluded"),
    # --- clearances (unobtainable on an H-1B) ---
    ("Requires an active Top Secret clearance.", "excluded"),
    ("This role requires a security clearance.", "excluded"),
    ("Must hold a TS/SCI with polygraph.", "excluded"),
    # --- affirmative sponsorship ---
    ("We will sponsor visas for exceptional candidates.", "offered"),
    ("Visa sponsorship available for this position.", "offered"),
    ("Sponsorship is provided for qualified applicants.", "offered"),
    ("We offer immigration support and relocation assistance.", "offered"),
    ("We are happy to sponsor H-1B transfers.", "offered"),
    # --- neutral: must NOT be misread in either direction ---
    ("Are you legally authorized to work in the United States?", "unknown"),
    ("We are an equal opportunity employer.", "unknown"),
    ("Senior DevOps Engineer working on Kubernetes and Terraform at scale.", "unknown"),
    ("You will own our CI/CD pipelines and on-call rotation.", "unknown"),
]

# An exclusion anywhere in the posting outranks generic sponsorship boilerplate.
PRECEDENCE = [
    ("We support immigration for many roles. This particular role is not eligible "
     "for immigration sponsorship.", "excluded"),
]

# Real text from live postings that must NOT be read as a visa refusal.
# The anti-recruiting-scam disclaimer is near-universal on Greenhouse boards and
# contains "not authorized, encouraged, or sponsored" — it wrongly excluded three
# Iterable roles before sponsor-verb patterns were gated on immigration context.
FALSE_POSITIVE_GUARDS = [
    ("Iterable is not affiliated in any way to these impostors and we hereby confirm "
     "that such individuals/entities are not authorized, encouraged, or sponsored to "
     "act on behalf of Iterable. Such job opportunities are entirely fake.", "unknown"),
    ("This event is sponsored by our engineering team.", "unknown"),
    ("We do not sponsor sports teams or political campaigns.", "unknown"),
    ("Our open-source work is sponsored through GitHub Sponsors.", "unknown"),
]


# Government-line roles, detected from the TITLE. These postings rarely say
# "clearance" anywhere -- Palantir's "SRE - US Government" and Okta's FedRAMP
# roles read as ordinary listings -- but they gate on U.S. Person status, which
# an H-1B holder cannot satisfy. 12 such roles reached the shortlist before this.
# The negatives matter as much: "governance" and "federated" must not trip it.
GOV_LINE = [
    ("Ordinary description about Kubernetes and Terraform.",
     "Site Reliability Engineer - US Government", "excluded"),
    ("Platform work on our cloud.", "Staff Site Reliability Engineer (FedRAMP)", "excluded"),
    ("Infrastructure role.", "DevOps Engineer, Public Sector", "excluded"),
    ("Cloud role.", "Cloud Engineer, GovCloud", "excluded"),
    ("Defense-adjacent infrastructure.", "Infrastructure Engineer, DoD Programs", "excluded"),
    ("We sell to government customers among others.", "Senior DevOps Engineer", "unknown"),
    ("Own our data governance tooling.", "Data Governance Engineer", "unknown"),
    ("Build our federated identity layer.", "Platform Engineer, Federated Search", "unknown"),
    ("Standard reliability work.", "Staff Site Reliability Engineer - Kubernetes", "unknown"),
]


def main():
    failures = []
    for body, title, want in GOV_LINE:
        got, hits = classify_sponsorship(body, title)
        if got != want:
            failures.append((title, want, got))
            print(f"FAIL  got={got:<9} want={want:<9} title={title[:60]!r}")
        else:
            print(f"pass  {got:<9} title={title[:56]!r}")

    for text, want in CASES + PRECEDENCE + FALSE_POSITIVE_GUARDS:
        got, hits = classify_sponsorship(text)
        if got != want:
            failures.append((text, want, got))
            print(f"FAIL  got={got:<9} want={want:<9} {text[:70]!r}")
        else:
            print(f"pass  {got:<9} {text[:60]!r}")

    total = len(CASES) + len(PRECEDENCE) + len(FALSE_POSITIVE_GUARDS) + len(GOV_LINE)
    print(f"\n{total - len(failures)}/{total} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
