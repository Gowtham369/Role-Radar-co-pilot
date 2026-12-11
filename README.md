# Role Radar — Job-Application Co-Pilot

A personal, self-hosted dashboard that finds **DevOps / Data / AI / Site Reliability Engineer**
roles, ranks them against your skills, tracks your applications, and can help fill out and
answer application forms — with you always in the loop.

> **How it stays ToS-safe:** Role Radar does **not** scrape or automate LinkedIn. It pulls jobs
> straight from the companies' own applicant-tracking systems (Greenhouse, Lever, Ashby) and a
> free public feed (Remotive), and it applies through those same official application pages.
> Nothing here touches your LinkedIn account.

---

## Features

- **Job aggregator** — live roles from ~55 companies via public ATS APIs + Remotive, auto-refreshed 4×/day.
- **Match scoring** — every job scored against your skills (mined from the full posting), sortable "best match" first.
- **Application pipeline** — a kanban board: Saved → Applied → Interviewing → Offer → Rejected, with notes.
- **Auto-fill applications** — a Playwright agent opens a job's real application page, fills it from your
  profile, uploads your résumé, and **leaves it open for your review** (never submits unless you opt in).
- **AI screening-question agent** *(optional)* — drafts answers to free-text questions ("years with X",
  "why this company") using Claude, grounded **strictly** in your profile. It **never fabricates**, and
  AI-drafted answers always pause for your review.
- **AI fit ranking** *(optional)* — **✦ AI rank top 10** has Claude score the jobs on screen 0–100 on
  technical, experience and career fit, with honest strengths and gaps. Cached, so a job is scored once
  until your resume changes.
- **Tailored resume + cover letter per job** *(optional)* — **✎ Tailor** drafts both from your master
  resume, has a second "hiring manager" pass critique them, then a plain-code fact check removes any
  number, employer, degree or certificate that isn't in your own resume. Saved as PDF next to the job;
  the auto-apply modal can upload it instead of your default resume.
- **$5/month spend cap** on all AI features together, with an alert when reached.
- **H-1B sponsor check** — each job shows whether the employer actually files H-1Bs (from public
  Department of Labor records) and flags postings that say "no sponsorship" or "US citizens only".
  A **🛂 H-1B sponsors** filter keeps only sponsor-friendly roles. Runs locally; company names you
  look up never leave your machine.
- **Strict filters** — hides roles above your seniority band (Staff, Principal, Lead, Manager, ...),
  roles asking for more years than you set, clearance / citizenship roles, contract and part-time
  roles, and help-desk / support titles. The dashboard says how many were hidden and why.
- **Application history** — import past applications from other tools (e.g. a Tsenta CSV export) so
  jobs you've already applied to are hidden and no company gets more than a few applications in a
  short window (default 2 in 7 days, 4 in 14 days). `python3 history.py stats` shows applications
  and outcomes per role family.
- **Saved answers** — answer a recurring form question once (salary, countries you can work in,
  GitHub, notice period) and auto-fill reuses it. Close-but-not-exact matches hold the application
  for your review.

---

## Prerequisites

- **Python 3.9+** (uses only the standard library for the core app)
- **pip**
- A desktop OS with a visible display for the auto-apply feature (macOS, Windows, or Linux with a GUI) —
  it opens a real browser window you can watch and review.
- *(Optional)* an **Anthropic API key** for the AI answering agent.

---

## Quick start

```bash
# 1. Clone and enter the repo
git clone https://github.com/Gowtham369/Role-Radar-co-pilot.git
cd Role-Radar-co-pilot

# 2. Create a virtual environment and install dependencies
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python3 -m playwright install chromium   # browser for auto-apply

# 3. Create your local config files (these are git-ignored)
cp profile.example.json profile.json
cp .env.example .env               # optional — only for the AI agent

# 4. Set a dashboard login (creates auth.json)
python3 set_password.py

# 5. (Optional) download the H-1B sponsor index (~8 MB, refresh each quarter with --force)
python3 sponsors.py install

# 6. Pull the first batch of jobs
python3 scraper.py

# 7. Run the dashboard
python3 server.py
```

Then open **http://localhost:8765** and sign in with the username/password you just set.

---

## First-time configuration

### 1. Dashboard login (required)
`python3 set_password.py` prompts for a username and a password (10+ characters) and writes
`auth.json` (PBKDF2-SHA256, readable only by you; git-ignored). Run it again any time to change the
login. An older `auth.json` keeps working and is upgraded to the new hash the next time you sign in.
After 5 wrong passwords in 15 minutes, sign-in pauses for that device.

### 2. Your profile (required)
`cp profile.example.json profile.json`, then fill it in from the **Profile** page in the app
(or edit the JSON directly). Fields:

| Field | Used for |
|---|---|
| `first_name`, `last_name`, `email`, `phone`, `location`, `linkedin`, `website` | Auto-filling application forms |
| `resume_path` | **Absolute path** to your résumé PDF on this machine (for upload) |
| `skills` | Comma-separated — powers match scoring |
| `experience_summary` | Free-text background — the **only** facts the AI agent may use |
| `cover_letter` | Used when a form asks for one |
| `work_authorized_us`, `require_sponsorship` | Yes/No answers on forms |
| `auto_submit` | Default: fill & pause for review. `true` = submit automatically when clean |
| `ai_answer_questions` | Enable the AI agent to draft screening-question answers |

`profile.json` is git-ignored — your data never gets committed.

### 3. Companies to track (optional)
`companies.json` lists the ATS boards to scrape, grouped by provider (`greenhouse`, `lever`, `ashby`),
each `{"slug": "...", "name": "..."}`. Add more companies by finding their ATS slug (the identifier in
their careers-page URL). Re-run `python3 scraper.py` after editing.

If a company's H-1B badge is wrong or missing, its brand name probably differs from the legal name it
files under (Instacart files as "Maplebear Inc."). Add the legal name as `"h1b_name"`:
`{"slug": "instacart", "name": "Instacart", "h1b_name": "Maplebear Inc."}`. Check a name with
`python3 sponsors.py check "Maplebear Inc."`.

---

## H-1B sponsorship check

Two signals, both computed locally on each refresh:

1. **What the posting says.** The full job description is scanned for "we do not sponsor",
   "must be a US citizen", "active security clearance" and the like (red badge), or for an offer of
   visa sponsorship (green badge).
2. **What the employer has done.** Every H-1B and green-card filing is public in Department of Labor
   records. `python3 sponsors.py install` downloads a pre-built index of those filings (FY2020 onward,
   ~325k employers, verified by SHA-256) into `data/h1b/`. Each company then gets a tier:

| Badge | Meaning |
|---|---|
| H-1B: strong | Recent filings **and** green-card filings, few placed at client sites |
| H-1B: moderate | Recent filings, little green-card evidence |
| H-1B: weak | Old or very few filings |
| H-1B: staffing firm | Most filings place workers at client sites |
| No H-1B filings | The employer matched and has no filings |

A badge ending in **?** (dashed border) is a best-guess name match; hover to see which employer it
matched. If **Profile → Require sponsorship** is **Yes**, postings that rule sponsorship out are hidden
automatically (the result count says how many). A tier describes past filings, not a promise for any
given role, and none of this is legal advice. The index and matching rules come from the MIT-licensed
[career-ops](https://github.com/santifer/career-ops) H-1B plugin and
[h1b-sponsor-data](https://github.com/msampath/h1b-sponsor-data); see `THIRD_PARTY_NOTICES.md`.

---

## Strict filters, history and saved answers

**Strict filters** are on by default. Tune them on the **Profile** page (titles to hide, the most
years a posting may ask for, the per-company limits) or switch them off there. Add
`show_filtered=1` to `/api/jobs` to see hidden roles with the reason each was hidden.

**Import history** once, then again whenever you want to refresh it (re-importing replaces the
previous import from that tool):

```bash
python3 history.py import-tsenta tsenta_applications.csv tsenta_tracker.csv
python3 history.py stats
```

The applications CSV needs `companyName`, `jobTitle`, `url`, `createdAt` and `status` columns; only
rows with a sent status (`COMPLETED`) count. The optional tracker CSV (`applicationId`, `status`)
adds outcomes such as `REJECTED` or `INTERVIEWING`. Jobs you move to **Applied** in Role Radar's
own pipeline count toward the limits too.

**Saved answers** live on the **Profile** page (or `python3 answers.py add "question" "answer"`).
Auto-fill uses them before the AI agent. An exact match (ignoring case, punctuation and
"required") is treated like a profile field; a close match is filled but holds the application for
your review.

---

## Enabling the AI agent (optional)

The AI screening-question agent needs the `anthropic` package (already in `requirements.txt`) and an API key.

1. Get a key at **https://console.anthropic.com** → Settings → API Keys.
   - This is **Anthropic API** billing (pay-as-you-go), **separate from a Claude Pro subscription**.
   - Add a payment method / credits under Console → Billing. Consider setting an account-wide usage limit there.
2. Put the key in `.env`:
   ```
   ANTHROPIC_API_KEY=sk-ant-...
   ```
3. Restart the server. On the **Profile** page the agent badge turns **ready**, and a live
   "Draft answer" tester lets you try it.

**Cost:** roughly **$0.003–0.005 per question** (a few cents per application). A built-in cap
(default **$5/month**, set via `AGENT_MONTHLY_BUDGET_USD`) meters real usage and pauses the agent
when reached — with a desktop alert (macOS), an in-app banner, and a log line in `data/agent_alerts.log`.

**Safety:** the agent answers only from your profile and **declines** anything it can't ground (it will
not invent years of experience). AI-drafted answers **always** pause for your review — they are never
auto-submitted, even with `auto_submit` on.

### AI ranking and tailored resumes

Both use the same key and the same monthly cap as the screening-question agent.

1. On the **Profile** page, paste your whole resume as text into **Master resume** and save. This is
   the only source either feature may use: tailoring can reorder, select and reword it, never add to it.
2. On the dashboard, filter to the jobs you care about and press **✦ AI rank top 10**. Each ranked job
   gets a **✦ score** under its keyword match (hover for strengths and gaps), and the list sorts by it.
   Press again to rank the next 10; it skips jobs already ranked. About 3 cents per 10 jobs.
3. On a job worth applying to, press **✎ Tailor**. In a minute or two you get a resume and cover letter
   (PDF, plus plain text for pasting), the posting's requirements you meet and don't, posting keywords
   missing from the resume, and a list of anything the fact check removed. About $0.10–0.15 per job.
   If only a short summary of the posting was saved, it asks you to paste the full description.
4. **⚡ Auto-apply** then offers **"Use the tailored resume and cover letter"** for that job.

Always read a tailored resume before you send it. Files are saved in `data/tailored/` (git-ignored).
PDFs are made with the same Playwright Chromium that auto-apply uses; without it you get an HTML file
to print to PDF.

The ranking rubric and the draft → review → revise loop are adapted from
[ai-job-search](https://github.com/MadsLorentzen/ai-job-search) by Mads Lorentzen (MIT); see
`THIRD_PARTY_NOTICES.md`.

---

## Using the app

- **Dashboard** — US roles, tiles per category, search, category filters, and **⌁ Best match** sort.
  **✦ AI rank top 10** adds Claude's fit score. Each row has **View posting**, **＋ Track**,
  **✎ Tailor**, and **⚡ Auto-apply**.
- **New positions** — all tracked roles worldwide with a location picker.
- **Recent** — roles grouped by posting age.
- **Pipeline** — your kanban board; move cards, add notes, remove.
- **Profile** — your details, the AI toggle + tester, spend meter, and auto-apply history.

**Auto-apply flow:** click **⚡ Auto-apply** → an approval modal shows who you're applying as and a
per-job **"Auto-submit this one"** checkbox → **Approve & run** opens the application in a browser on
your machine, fills it, and (unless you chose auto-submit) leaves it open for your final Submit. It never
solves CAPTCHAs, and it moves the job to **Applied** in your pipeline.

---

## Configuration reference

### Environment variables (via `.env` or your shell)
| Variable | Default | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | — | Enables the AI agent |
| `AGENT_MONTHLY_BUDGET_USD` | `5` | Monthly spend cap for the AI agent |
| `ROLE_RADAR_HOST` | `127.0.0.1` | Set to `0.0.0.0` to reach the dashboard from other devices on your network |
| `ROLE_RADAR_PORT` | `8765` | Dashboard port |

### Files (all git-ignored unless noted)
| Path | What |
|---|---|
| `auth.json` | Dashboard login (created by `set_password.py`) |
| `profile.json` | Your profile (copy from `profile.example.json`) |
| `.env` | Local secrets (copy from `.env.example`) |
| `companies.json` | ATS boards to scrape *(tracked)* |
| `data/jobs.json` | Scraped jobs (created by the scraper) |
| `data/tracker.json` | Your pipeline |
| `data/applications.json` | Auto-apply history log |
| `data/usage.json` | AI spend ledger (monthly) |
| `data/agent_alerts.log` | Budget-alert log |
| `data/h1b/` | H-1B index and lookup cache (created by `sponsors.py install`) |
| `data/history.json` | Imported application history (created by `history.py import-tsenta`) |
| `data/answers.json` | Your saved answers to screening questions |
| `data/ranks.json` | Cached AI fit scores |
| `data/tailored/` | Tailored resumes and cover letters, one folder per job |

### The server
- Listens on **`127.0.0.1:8765`** — only this computer can reach it. To use it from your phone on the
  same Wi-Fi, set `ROLE_RADAR_HOST=0.0.0.0` in `.env` (the dashboard holds your profile and can launch
  applications, so only do this on a network you trust). Sessions are in-memory and expire after 30
  days; a restart or **Sign out** ends them.
- Auto-refreshes jobs at **3, 7, 10, 15** US Central; you can also hit **Refresh jobs** in the UI.

---

## Project layout

```
scraper.py        Pull + categorize jobs from ATS APIs + Remotive; mine tech terms  -> data/jobs.json
matching.py       Skills-based match scoring
server.py         stdlib HTTP dashboard + JSON API (port 8765); loads .env
applier.py        Playwright form-filler (human-in-the-loop; never does CAPTCHAs)
agent.py          AI screening-question answerer (Anthropic SDK) + $5 budget cap
tailor.py         AI fit ranking + tailored resume / cover letter per job (same budget)
sponsors.py       H-1B sponsor index (install/lookup) and posting-language check
filters.py        Strict filters: seniority, years asked, clearance, contract, support titles
history.py        Past applications (Tsenta import), already-applied check, per-company limits
answers.py        Saved answers to recurring screening questions
auth.py           Password hashing, sessions, sign-in throttling
storage.py        Atomic JSON file writes shared by everything above
set_password.py   Create/rotate the dashboard login
companies.json    ATS boards to scrape (+ optional h1b_name pins)
static/           Frontend (aurora-glass dark theme): dashboard, pipeline, profile, ...
tests/            Unit tests: python3 -m unittest discover tests
```

---

## Troubleshooting

- **Login page rejects me / server error on sign-in** — you haven't run `python3 set_password.py` yet
  (no `auth.json`).
- **Profile page is blank** — fill it in and press Save; `profile.json` is created for you.
- **No H-1B badges** — run `python3 sponsors.py install`, then **Refresh jobs**.
- **Dashboard is empty** — run `python3 scraper.py` once, or click **Refresh jobs**.
- **`Address already in use` on start** — a server is already running:
  `lsof -ti tcp:8765 | xargs kill -9` (macOS/Linux), then start again.
- **Auto-apply "profile incomplete"** — it needs at least your name, email, and a valid `resume_path`
  pointing to a real PDF.
- **AI agent shows "not set up"** — set `ANTHROPIC_API_KEY` in `.env` and restart the server.
- **Playwright errors on auto-apply** — run `python3 -m playwright install chromium`.
- **No desktop budget alert** — the desktop notification uses macOS `osascript`; on other OSes it silently
  no-ops, but the in-app banner and `data/agent_alerts.log` still work.

---

## Responsible use

This is a personal productivity tool. You are responsible for what you submit: review applications before
sending, keep your profile truthful, and let the AI agent draft from real facts only. Applying through
official ATS pages (not LinkedIn automation) keeps you within site terms and protects your accounts.
