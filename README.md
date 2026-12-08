# job-scout

Self-hosted, human-in-the-loop (HITL) job discovery and semantic scoring pipeline built for **AI/ML, Software/Python/Backend, Data/Analytics, Cloud/SRE/DevOps, QA Automation, Embedded/RTOS, and IT/Bilişim** roles. Designed to run 24/7 on a hardened **Raspberry Pi 5** under a least-privilege Linux user (`systemd --user` timers, zero `sudo`) without heavy workflow engines or brittle browser scraping.

**Demo Video (1080p60, 1:23):** [Watch technical walkthrough on YouTube](https://youtu.be/M6DZeqNjQFo)

---

## Architecture

```text
Public ATS APIs, JSON Job Boards & RSS Feeds (54 ATS boards + 5 JSON feeds + 2 RSS feeds = 61 active sources)
  ├── Concurrent httpx.AsyncClient + asyncio.Semaphore(8)
  ├── Greenhouse (21) · Lever (9) · Ashby (23) · Workable (1)
  ├── Arbeitnow · Remotive · RemoteOK · Jobicy · Himalayas
  └── Public RSS/Atom feeds (WeWorkRemotely Programming, TÜBİTAK + configurable opt-in RSS hooks)
          │
          ▼
  Deterministic Hard Filter (zero LLM cost)
  ├── Drops stale (>MAX_JOB_AGE_DAYS, default 21d), Senior/Staff/Lead, explicit 5+ yrs reqs, non-tech, US-only
  ├── Preserves company-bio year mentions ("10 years of experience in AI..."), 2-4 yr ranges & EU-relocation companies
  ├── Avoids US state ISO collisions ("Berlin, DE", "Munich, DE", "Bengaluru, IN")
  └── Classifies into Tier 1 (Global/EU Remote & Visa/Relocation) / Tier 2 (TR Remote) / Tier 3 (TR Target Cities)
          │
          ▼
  SQLite Deduplication (data/job_scout.db; untouched in --dry-run)
          │
          ▼
  Gemini Batch Semantic Scoring (Structured JSON, default 5 jobs/batch, up to 35/run)
  ├── Scores 0–100 against candidate profile (profile.md) via google-genai Interactions API
  ├── Validates returned job_keys against sent batch + bounded exponential backoff on HTTP 429/5xx
  ├── Extracts visa/relocation signal, fit rationale, gap/risk, highlight projects & follow-up draft
  └── Falls back gracefully to heuristic pre-scoring when GEMINI_API_KEY or profile.md is missing (--no-ai)
          │
          ▼
  HITL Outputs & Observability
  ├── Google Sheets live upsert webhook (verifies JSON `ok: true`, preserves manual application status)
  ├── ntfy push notifications (fault-isolated; marks all qualifying hits cleanly)
  ├── Optional SMTP daily digest (decoupled from ntfy status; Gmail App Password)
  ├── Uptime Kuma push heartbeats
  └── Markdown & CSV daily reports (data/reports/)
```

## Key Engineering Choices

- **Zero Auto-Apply (Human-in-the-Loop):** Automates high-signal discovery and structured triage while keeping every CV adaptation and submission decision human-reviewed.
- **API & RSS-First over Scraping:** Queries public JSON ATS boards, remote job APIs, and standard RSS/Atom feeds concurrently via `httpx.AsyncClient` (`asyncio.Semaphore(8)`)—no headless browsers, no CAPTCHA bypassing, deterministic parsing.
- **Why LinkedIn & Kamu Portals Are Not Scraped Directly:** LinkedIn recruiter posts are behind authentication and anti-bot/ToS restrictions, and Turkish public-sector portals (`kamuilan.sbb.gov.tr`, `ilan.gov.tr`, Kariyer Kapısı) do not expose official public RSS/JSON APIs. Instead of brittle scraping, `companies.json` includes verified public RSS feeds (e.g., `tubitak.gov.tr/rss.xml`), an optional opt-in Google News Turkish `bilişim personeli` RSS entry (disabled by default due to Google News rate limits), and clean manual search bookmarks:
  - [Kariyer Kapısı (CBİKO)](https://isealimkariyerkapisi.cbiko.gov.tr/) — official Turkish public-sector / KPSS & sözleşmeli bilişim postings
  - [Kamu İlan (SBB)](https://kamuilan.sbb.gov.tr/) — public-sector recruitment announcements
  - [LinkedIn Jobs — Turkey Junior Software / AI / IT (Past 24h)](https://www.linkedin.com/jobs/search/?keywords=junior%20OR%20%22new%20grad%22%20%28python%20OR%20AI%20OR%20ML%20OR%20software%20OR%20bili%C5%9Fim%29&location=Turkey&f_TPR=r86400)
- **Cost & Noise Control:** Deterministic rule filters prune raw listings down to fresh, role-relevant candidates before calling Gemini in batches (`AI_BATCH_SIZE=5`, `MAX_AI_SCORE_PER_RUN=35`).
- **Least-Privilege Deployment:** Runs as a dedicated non-`sudo`, non-`docker` Linux user on Raspberry Pi 5 (`systemd --user` timer 5x daily at **08:00, 12:00, 15:00, 18:00, and 22:00** with `RandomizedDelaySec=180`, `MemoryMax=300M`, and `Persistent=true` for catch-up after downtime).
- **Status-Preserving Sync:** The included Google Apps Script webhook (`apps_script_webhook.gs`) performs idempotent `JobKey` upserts and preserves user-edited application statuses (`Durum` column) when upgrading a heuristic row to a Gemini-scored row.

## Quick Start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

cp .env.example .env
cp profile.example.md profile.md
# Edit .env (optional: GEMINI_API_KEY, NTFY_URL, SHEETS_WEBHOOK_URL,
# SHEETS_WEBHOOK_TOKEN, UPTIME_KUMA_PUSH_URL, SMTP_*, MIN_SHEETS_SCORE)
# Edit profile.md with your own candidate profile

# Dry run (collect + filter + print top 15 pre-scored candidates; no DB file created, no notifications)
job-scout --dry-run

# Full run
job-scout

# Useful CLI flags
job-scout --no-ai        # Heuristic pre-score only
job-scout --no-notify    # Skip ntfy & SMTP notifications
job-scout --push-stored  # Push top 25 stored DB jobs to Google Sheets
job-scout --stats        # Print DB summary & top 15 stored jobs
job-scout -v             # Enable DEBUG logging
```

## Development, Tests & CI

```bash
pip install -e ".[dev]"
ruff check src tests
pytest -v
```

GitHub Actions (`.github/workflows/ci.yml`) automatically runs `ruff check` and `pytest` on every push to `main` and pull request.

## Systemd User Timer Deployment

Template units are included under `systemd/` (expecting checkout at `~/job-scout`):

```bash
mkdir -p ~/.config/systemd/user
cp systemd/job-scout.service systemd/job-scout.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now job-scout.timer
systemctl --user list-timers job-scout.timer
```

## Project Structure

```text
job-scout/
├── pyproject.toml                 # Packaging, `job-scout` CLI entrypoint, ruff & pytest config
├── LICENSE                        # MIT License
├── .github/workflows/ci.yml       # GitHub Actions CI (ruff + pytest)
├── companies.json                 # Target ATS boards (54), JSON feeds (5) & public RSS feeds
├── apps_script_webhook.gs         # Google Sheets idempotent upsert webhook (Apps Script)
├── profile.example.md             # Candidate profile template (copy to gitignored profile.md)
├── .env.example                   # Environment & threshold configuration template
├── requirements.txt               # Core dependencies (httpx, pydantic, google-genai, python-dotenv)
├── systemd/
│   ├── job-scout.service          # Oneshot user service (Nice=10, MemoryMax=300M)
│   └── job-scout.timer            # 5x daily schedule (08:00, 12:00, 15:00, 18:00, 22:00)
├── tests/                         # Pytest unit test suite (filters, db, notify, scorer, sources, cli)
└── src/job_scout/
    ├── __main__.py                # Module entrypoint (python -m job_scout)
    ├── main.py                    # CLI orchestration & flags (`job-scout`)
    ├── config.py                  # Settings dataclass & .env loader
    ├── models.py                  # JobPosting dataclass & Pydantic evaluation schemas
    ├── sources.py                 # Concurrent async httpx collectors (Semaphore=8) + RSS/Atom parser
    ├── filters.py                 # Freshness, seniority, role, experience, geo filters & pre-scoring
    ├── db.py                      # SQLite schema, deduplication & query helpers
    ├── scorer.py                  # Batched Gemini evaluator with key validation & 429/5xx retry
    └── notify.py                  # Markdown/CSV reports, ntfy, Google Sheets, SMTP & Uptime Kuma
```
