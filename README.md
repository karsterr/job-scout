# job-scout

Self-hosted, human-in-the-loop (HITL) job discovery and semantic scoring pipeline built for **AI/ML, ML Systems, and Python Backend** roles. Designed to run 24/7 on a hardened **Raspberry Pi 5** under a least-privilege Linux user (`systemd --user` timers, zero `sudo`) without heavy workflow engines or brittle browser scraping.

---

## Architecture

```text
Public ATS APIs & Remote Feeds (54 ATS boards + 3 remote feeds = 57 sources)
  ├── Greenhouse (21) · Lever (9) · Ashby (23) · Workable (1)
  └── Arbeitnow · Remotive · RemoteOK
          │
          ▼
  Deterministic Hard Filter (zero LLM cost)
  ├── Drops stale (>MAX_JOB_AGE_DAYS, default 21d), Senior/Staff/Lead/4+ yrs, non-tech, US-only
  └── Classifies into Tier 1 (Global/EU Remote & Visa) / Tier 2 (TR Remote) / Tier 3 (Target Cities)
          │
          ▼
  SQLite Deduplication (data/job_scout.db)
          │
          ▼
  Gemini Batch Semantic Scoring (Structured JSON, default 5 jobs/batch, up to 20/run)
  ├── Scores 0–100 against candidate profile (profile.md) via google-genai Interactions API
  ├── Extracts visa/relocation signal, fit rationale, gap/risk, highlight projects & follow-up draft
  └── Falls back gracefully to heuristic pre-scoring when GEMINI_API_KEY is unset (or --no-ai)
          │
          ▼
  HITL Outputs & Observability
  ├── Google Sheets live upsert webhook (preserves manual application status on upgrades)
  ├── ntfy push notifications for high-scoring hits (>= MIN_NOTIFY_SCORE)
  ├── Optional SMTP daily digest (Gmail App Password)
  ├── Uptime Kuma push heartbeats
  └── Markdown & CSV daily reports (data/reports/)
```

## Key Engineering Choices

- **Zero Auto-Apply (Human-in-the-Loop):** Automates high-signal discovery and structured triage while keeping every CV adaptation and submission decision human-reviewed.
- **ATS API-First over Scraping:** Queries public JSON boards directly via `httpx`—no headless browsers, no CAPTCHA bypassing, deterministic parsing.
- **Cost & Noise Control:** Deterministic rule filters prune raw listings down to fresh, role-relevant candidates before calling Gemini in batches (`AI_BATCH_SIZE=5`, `MAX_AI_SCORE_PER_RUN=20`).
- **Least-Privilege Deployment:** Runs as a dedicated non-`sudo`, non-`docker` Linux user on Raspberry Pi 5 (`systemd --user` timers at 09:15 and 18:00 with `RandomizedDelaySec=180`, `MemoryMax=300M`, and `Persistent=true` for catch-up after downtime).
- **Status-Preserving Sync:** The included Google Apps Script webhook (`apps_script_webhook.gs`) performs idempotent `JobKey` upserts and preserves user-edited application statuses (`Durum` column) when upgrading a heuristic row to a Gemini-scored row.

## Quick Start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
cp profile.example.md profile.md
# Edit .env (optional: GEMINI_API_KEY, NTFY_URL, SHEETS_WEBHOOK_URL,
# SHEETS_WEBHOOK_TOKEN, UPTIME_KUMA_PUSH_URL, SMTP_*, MIN_SHEETS_SCORE)
# Edit profile.md with your own candidate profile

# Dry run (collect + filter + print top 15 pre-scored candidates; no inserts or notifications)
PYTHONPATH=src python -m job_scout --dry-run

# Full run
PYTHONPATH=src python -m job_scout

# Useful CLI flags
PYTHONPATH=src python -m job_scout --no-ai        # Heuristic pre-score only
PYTHONPATH=src python -m job_scout --no-notify    # Skip ntfy & SMTP notifications
PYTHONPATH=src python -m job_scout --push-stored  # Push top 25 stored DB jobs to Google Sheets
PYTHONPATH=src python -m job_scout --stats        # Print DB summary & top 15 stored jobs
PYTHONPATH=src python -m job_scout -v             # Enable DEBUG logging
```

## Systemd User Timer Deployment

Template units are included under `systemd/` (expecting checkout at `~/job-scout`):

```bash
mkdir -p ~/.config/systemd/user
cp systemd/job-scout.service systemd/job-scout.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now job-scout.timer
```

## Project Structure

```text
job-scout/
├── companies.json                 # Target ATS company boards (54) & remote feed toggles (3)
├── apps_script_webhook.gs         # Google Sheets idempotent upsert webhook (Apps Script)
├── profile.example.md             # Candidate profile template (copy to gitignored profile.md)
├── .env.example                   # Environment & threshold configuration template
├── requirements.txt               # Core dependencies (httpx, pydantic, google-genai, python-dotenv)
├── systemd/
│   ├── job-scout.service          # Oneshot user service (Nice=10, MemoryMax=300M)
│   └── job-scout.timer            # Twice-daily schedule (09:15 & 18:00, Persistent=true)
└── src/job_scout/
    ├── __main__.py                # Module entrypoint (python -m job_scout)
    ├── main.py                    # CLI orchestration & flags
    ├── config.py                  # Settings dataclass & .env loader
    ├── models.py                  # JobPosting dataclass & Pydantic evaluation schemas
    ├── sources.py                 # Synchronous httpx collectors for 4 ATS APIs + 3 remote feeds
    ├── filters.py                 # Freshness, seniority, role, geo filters & heuristic pre-scoring
    ├── db.py                      # SQLite schema, deduplication & query helpers
    ├── scorer.py                  # Batched Gemini structured-output semantic evaluator
    └── notify.py                  # Markdown/CSV reports, ntfy, Google Sheets, SMTP & Uptime Kuma
```
