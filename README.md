# Role Radar — Job-Application Co-Pilot

> ## Local fork — H-1B transfer changes
>
> This clone diverges from upstream in five ways, all aimed at a candidate who
> needs H-1B transfer sponsorship:
>
> 1. **Visa sponsorship classifier** (`scraper.py`). Every posting is scanned
>    while the full description is still in hand and tagged
>    `sponsorship = offered | unknown | excluded`. `excluded` means the posting
>    refuses sponsorship, restricts to citizens/green-card holders, or requires a
>    security clearance. Matched evidence is kept in `sponsor_hits` so you can
>    see *why* a role was dropped. Covered by `test_sponsorship.py` (30 cases).
> 2. **Sponsorship filter in the API** (`server.py`). `/api/jobs?sponsorship=open`
>    hides excluded roles; `sponsorship=offered` keeps only explicit yeses.
>    `/api/meta` reports the three-way split.
> 3. **Verified company list** (`companies.json`, 120 boards, up from 67).
>    Rebuild it any time with `python3 tools/discover_companies.py`, which probes
>    every candidate slug against all three ATS providers and drops the dead ones
>    — three slugs in the original list (`deel`, `box`, `kraken`) had already
>    rotted and were silently returning nothing.
> 4. **Loopback-only server** (`server.py`). Upstream binds `0.0.0.0:8765`,
>    exposing your name, phone, email, and resume path to the whole LAN behind
>    one password. Now `127.0.0.1`.
> 5. **Profile seeded** for DevOps/SRE/Cloud roles in Dallas with
>    `require_sponsorship: Yes`.
>
> Sponsorship language in a posting is a *signal*, not a guarantee — 93% of
> postings say nothing either way. Verify the company with the
> [H1BGrader extension](https://h1bgrader.com/extension) before you invest time.


A personal, self-hosted dashboard that finds **DevOps / Data / AI / Site Reliability Engineer**
roles, ranks them against your skills, tracks your applications, and can help fill out and
answer application forms — with you always in the loop.

> **How it stays ToS-safe:** Role Radar does **not** scrape or automate LinkedIn. It pulls jobs
> straight from the companies' own applicant-tracking systems (Greenhouse, Lever, Ashby) and a
> free public feed (Remotive), and it applies through those same official application pages.
> Nothing here touches your LinkedIn account.

---

## Features

- **Job aggregator** — live roles from 120 verified company boards via public ATS APIs + Remotive, auto-refreshed 4×/day.
- **Visa sponsorship filter** — every posting tagged `offered` / `unknown` / `excluded`, with the matched phrase kept as evidence.
- **Match scoring** — every job scored against your skills (mined from the full posting), sortable "best match" first.
- **Application pipeline** — a kanban board: Saved → Applied → Interviewing → Offer → Rejected, with notes.
- **Auto-fill applications** — a Playwright agent opens a job's real application page, fills it from your
  profile, uploads your résumé, and **leaves it open for your review** (never submits unless you opt in).
- **AI screening-question agent** *(optional)* — drafts answers to free-text questions ("years with X",
  "why this company") using Claude, grounded **strictly** in your profile. It **never fabricates**, and
  AI-drafted answers always pause for your review.
- **$5/month spend cap** on the AI agent, with an alert when reached.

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
git clone https://github.com/bhulakshminarayana1-lumenpulse/Role-Radar-co-pilot.git role-radar
cd role-radar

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

# 5. Pull the first batch of jobs
python3 scraper.py

# 6. Run the dashboard
python3 server.py
```

Then open **http://localhost:8765** and sign in with the username/password you just set.

---

## First-time configuration

### 1. Dashboard login (required)
`python3 set_password.py` prompts for a username and password and writes `auth.json`
(salted SHA-256; git-ignored). Run it again any time to change the login.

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

---

## Using the app

- **Dashboard** — US roles, tiles per category, search, category filters, and **⌁ Best match** sort.
  Each row has **View posting**, **＋ Track**, and **⚡ Auto-apply**.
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

### The server
- Listens on **`127.0.0.1:8765`** — reachable at `http://localhost:8765` from this machine only. Sessions are in-memory, so a restart logs you out.
- Auto-refreshes jobs at **3, 7, 10, 15** US Central; you can also hit **Refresh jobs** in the UI.

---

## Project layout

```
scraper.py        Pull + categorize jobs from ATS APIs + Remotive; mine tech terms  -> data/jobs.json
matching.py       Skills-based match scoring
server.py         stdlib HTTP dashboard + JSON API (port 8765); loads .env
applier.py        Playwright form-filler (human-in-the-loop; never does CAPTCHAs)
agent.py          AI screening-question answerer (Anthropic SDK) + $5 budget cap
set_password.py   Create/rotate the dashboard login
companies.json    ATS boards to scrape
static/           Frontend (aurora-glass dark theme): dashboard, pipeline, profile, ...
```

---

## Troubleshooting

- **Login page rejects me / server error on sign-in** — you haven't run `python3 set_password.py` yet
  (no `auth.json`).
- **Profile page won't load** — you haven't created `profile.json` (`cp profile.example.json profile.json`).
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
