# job-scout

Self-hosted, human-in-the-loop (HITL) job discovery and semantic scoring pipeline built for **AI/ML, ML Systems, and Python Backend** roles. Designed to run 24/7 on a hardened **Raspberry Pi 5** under a least-privilege Linux user (`systemd --user` timers, zero `sudo`) without heavy workflow engines or brittle browser scraping.

---

## Architecture

```
Public ATS APIs & Remote Feeds (54+ sources, ~6,300 listings/run)
  ├── Greenhouse · Lever · Ashby · Workable (clean JSON APIs)
  └── Arbeitnow · Remotive · RemoteOK
          │
          ▼
  Deterministic Hard Filter (zero LLM cost)
  ├── Drops stale (>7d/21d), Senior/Staff/Lead/4+ yrs, non-tech, US-only
  └── Classifies into Tier 1 (Global/EU Remote & Visa) / Tier 2 (Local Remote) / Tier 3 (Target Cities)
          │
          ▼
  SQLite Deduplication (data/job_scout.db)
          │
          ▼
  Gemini Batch Semantic Scoring (Structured JSON, 5 jobs/batch)
  ├── Scores 0–100 against candidate profile (profile.md)
  ├── Extracts visa/relocation signal, fit rationale, gap/risk, highlight projects & 3-sentence follow-up draft
  └── Falls back gracefully to heuristic pre-scoring when GEMINI_API_KEY is unset
          │
          ▼
  HITL Outputs & Observability
  ├── Google Sheets live upsert webhook (preserves manual application status)
  ├── ntfy push notifications for high-scoring hits
  ├── Uptime Kuma push heartbeats
  └── Markdown & CSV daily reports (data/reports/)
```

## Key Engineering Choices

- **Zero Auto-Apply (Human-in-the-Loop):** Automates high-signal discovery and structured triage while keeping every CV adaptation and submission decision human-reviewed.
- **ATS API-First over Scraping:** Queries public JSON boards directly—no headless browsers, no CAPTCHA bypassing, deterministic parsing.
- **Cost & Noise Control:** Hard rule filters prune ~99.8% of ~6,300 fetched listings down to ~10–15 fresh candidates before calling the LLM in batches of 5.
- **Least-Privilege Deployment:** Runs as a dedicated non-`sudo`, non-`docker` Linux user on Raspberry Pi 5 (`systemd --user` timers at 09:15 and 18:00, `Persistent=true` for automatic catch-up after downtime).
- **Status-Preserving Sync:** The included Google Apps Script webhook (`apps_script_webhook.gs`) performs idempotent `JobKey` upserts and preserves user-edited application statuses (`Applied`, `Interview`, `Rejected`, `Skipped`).

## Quick Start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
cp profile.example.md profile.md
# Edit .env (optional GEMINI_API_KEY, NTFY_URL, SHEETS_WEBHOOK_URL, UPTIME_KUMA_PUSH_URL)
# Edit profile.md with your own candidate profile

# Dry run (collect + filter only, no DB writes or notifications)
PYTHONPATH=src python -m job_scout --dry-run

# Full run
PYTHONPATH=src python -m job_scout

# Database summary
PYTHONPATH=src python -m job_scout --stats
```

## Systemd User Timer Deployment

Template units are included under `systemd/`:

```bash
mkdir -p ~/.config/systemd/user
cp systemd/job-scout.service systemd/job-scout.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now job-scout.timer
```

## Project Structure

- `src/job_scout/sources.py` — Async/HTTP collectors for Greenhouse, Lever, Ashby, Workable, Arbeitnow, Remotive, and RemoteOK
- `src/job_scout/filters.py` — Freshness, seniority, role, and geographic hard filters + tiering
- `src/job_scout/db.py` — SQLite storage and deduplication
- `src/job_scout/scorer.py` — Batched Gemini structured-output semantic evaluator
- `src/job_scout/notify.py` — Markdown/CSV reporter, `ntfy`, Google Sheets webhook, SMTP digest, and Uptime Kuma push heartbeat
- `companies.json` — Configurable target company ATS board registry
- `apps_script_webhook.gs` — Google Sheets idempotent upsert webhook
