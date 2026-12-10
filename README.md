# job-scout

Self-hosted, human-in-the-loop (HITL) job discovery and semantic scoring pipeline built for **AI/ML, Software/Python/Backend, Data/Analytics, Cloud/SRE/DevOps, QA Automation, Embedded/RTOS, and IT/Bilişim** roles. Designed to run 24/7 on a hardened **Raspberry Pi 5** under a least-privilege Linux user (`systemd --user` timers, zero `sudo`) without heavy workflow engines or brittle browser scraping.

**Demo Video (1080p60, 1:23):** [Watch technical walkthrough on YouTube](https://youtu.be/M6DZeqNjQFo)

---

## Architecture

```text
Public ATS APIs, JSON/XML Job Boards, HN Who Is Hiring, RSS Feeds, Jooble API & Gmail Alert IMAP (231 ATS boards + 8 JSON/XML feeds + 7 RSS feeds = 246 active zero-key sources + 2 opt-in channels)
  ├── Concurrent httpx.AsyncClient + asyncio.Semaphore(8)
  ├── Greenhouse (83) · Lever (11) · Ashby (83) · Workable (1) · SmartRecruiters (17) · Teamtailor (16) · Recruitee (5) · Personio (10) · Pinpoint (5)
  ├── Arbeitnow · Remotive · RemoteOK · Jobicy (4 slices) · Himalayas · WorkingNomads · SwissDevJobs · HN "Who is hiring?" (Algolia)
  ├── Public RSS/Atom feeds (WeWorkRemotely Programming/DevOps/Back-End/Full-Stack, BerlinStartupJobs, Python.org, TÜBİTAK)
  ├── Opt-in Jooble Official REST API (JOOBLE_API_KEY — Turkey & Remote AI/ML/Python/Linux queries)
  └── Opt-in Gmail Job-Alert IMAP Ingestion (read-only EXAMINE — LinkedIn, Kariyer.net, Indeed, Jooble & İŞKUR)
          │
          ▼
  Deterministic Hard Filter (zero LLM cost)
  ├── Drops stale (>MAX_JOB_AGE_DAYS, default 45d), Senior/Staff/Lead, explicit 5+ yrs reqs, non-tech, US-only
  ├── Preserves company-bio year mentions ("10 years of experience in AI..."), 2-4 yr ranges & EU-relocation companies
  ├── Avoids US state ISO collisions ("Berlin, DE", "Munich, DE", "Bengaluru, IN") & recognizes "Home based - EMEA"
  └── Classifies into Tier 1 (Global/EU Remote & Visa/Relocation) / Tier 2 (TR Remote) / Tier 3 (TR Target Cities & Districts)
          │
          ▼
  SQLite Deduplication (data/job_scout.db; untouched in --dry-run)
          │
          ▼
  Gemini Batch Semantic Scoring (Structured JSON, default 5 jobs/batch, up to 50/run)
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
- **API, RSS & Email-Alert First over Scraping:** Queries public JSON/XML/RSS ATS boards (Greenhouse, Lever, Ashby, Workable, SmartRecruiters, Teamtailor, Recruitee, Personio, Pinpoint), remote/EU job APIs & Hacker News "Who is hiring?" (Algolia), standard RSS/Atom feeds, and optional official REST/IMAP channels concurrently via `httpx.AsyncClient` (`asyncio.Semaphore(8)`)—no headless browsers, no CAPTCHA bypassing, deterministic parsing.
- **Why LinkedIn, Kariyer.net & Kamu Portals Are Not Scraped Directly:** LinkedIn, Kariyer.net, Indeed, and Turkish public-sector portals (`kamuilan.sbb.gov.tr`, Kariyer Kapısı) enforce authentication or anti-bot/ToS restrictions. Instead of brittle scraping, `job-scout` combines:
  1. **231 live-verified public ATS boards** (including Turkish tech/fintech/gaming/robotics companies and EU-relocation/automotive/embedded/Turkey subsidiaries via SmartRecruiters `country=tr`, Teamtailor, Recruitee, Personio, Pinpoint, Lever, Ashby, and Greenhouse),
  2. **Opt-in Jooble Official REST API** (`JOOBLE_API_KEY`),
  3. **Opt-in Gmail Job-Alert IMAP Ingestion** (`JOB_ALERT_IMAP_ENABLED=true`, read-only `EXAMINE`) to ingest your own native LinkedIn, Kariyer.net, Indeed, Jooble, and İŞKUR alert emails straight into the SQLite dedup → Gemini scorer → Sheets/ntfy pipeline, and
  4. Verified public RSS feeds (`tubitak.gov.tr/rss.xml`) plus clean manual bookmarks:
  - [Kariyer Kapısı (CBİKO)](https://isealimkariyerkapisi.cbiko.gov.tr/) — official Turkish public-sector / KPSS & sözleşmeli bilişim postings
  - [Kamu İlan (SBB)](https://kamuilan.sbb.gov.tr/) — public-sector recruitment announcements
  - [LinkedIn Jobs — Turkey Junior Software / AI / IT (Past 24h)](https://www.linkedin.com/jobs/search/?keywords=junior%20OR%20%22new%20grad%22%20%28python%20OR%20AI%20OR%20ML%20OR%20software%20OR%20bili%C5%9Fim%29&location=Turkey&f_TPR=r86400)
- **Cost & Noise Control:** Deterministic rule filters prune raw listings down to fresh, role-relevant candidates before calling Gemini in batches (`AI_BATCH_SIZE=5`, `MAX_AI_SCORE_PER_RUN=50`).
- **Least-Privilege Deployment:** Runs as a dedicated non-`sudo`, non-`docker` Linux user on Raspberry Pi 5 (`systemd --user` timer 5x daily at **08:00, 12:00, 15:00, 18:00, and 22:00** with `RandomizedDelaySec=180`, `MemoryMax=512M`, and `Persistent=true` for catch-up after downtime).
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

## Optional Source Expansions (Zero Scraping)

### 1. Jooble Official REST API (Free Key)

Jooble aggregates listings from Turkish and European job boards (including Kariyer.net, Indeed, and local portals) via an official REST API (`POST https://jooble.org/api/{api_key}`).

1. Request a free API key at [jooble.org/api/about](https://jooble.org/api/about).
2. Add it to `.env`:
   ```env
   JOOBLE_API_KEY=your-jooble-api-key
   # Optional: override default Turkey + Remote AI/ML/Python/Linux queries (semicolon-separated keywords@location)
   # JOOBLE_QUERIES=AI ML Python@Turkey;Junior Software Engineer Python@Turkey;Linux DevOps Backend@Turkey;Junior Python AI ML@Remote
   ```
3. When `JOOBLE_API_KEY` is unset, `job-scout` logs an info message and skips Jooble cleanly.

### 2. Gmail Job-Alert IMAP Ingestion (LinkedIn, Kariyer.net, Indeed, Jooble & İŞKUR)

Instead of scraping login-walled job boards, enable their **native email job alerts** and let `job-scout` read them via Gmail IMAP in strictly **read-only mode** (`EXAMINE` + `BODY.PEEK[]` — never marks emails as read or modifies your inbox):

1. Create saved job alerts (daily or instant) pointing to your Gmail address on:
   - **LinkedIn Jobs** (`jobalerts-noreply@linkedin.com`)
   - **Kariyer.net** (`kariyer.net`)
   - **Indeed** (`alert@indeed.com`)
   - **Jooble** (`jooble.org`) / **İŞKUR** (`iskur.gov.tr`)
2. *(Recommended)* Create a Gmail filter that applies a label such as `JobAlerts` to emails from those senders so `job-scout` only scans that folder.
3. Generate a Google **App Password** (requires 2-Step Verification; can reuse the same password used for SMTP digest) and enable IMAP in Gmail settings.
4. Set in `.env`:
   ```env
   JOB_ALERT_IMAP_ENABLED=true
   GMAIL_USER=you@gmail.com
   GMAIL_APP_PASSWORD=xxxx xxxx xxxx xxxx
   JOB_ALERT_IMAP_FOLDER=JobAlerts   # or INBOX
   JOB_ALERT_LOOKBACK_DAYS=3
   ```
5. Test read-only without touching SQLite: `job-scout --dry-run -v`. Parsed postings enter the exact same filter, SQLite deduplication, Gemini scoring, Google Sheets, and ntfy pipeline with source tags `email:linkedin`, `email:kariyernet`, `email:indeed`, `email:jooble`, and `email:iskur`.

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
├── companies.json                 # Target ATS boards (231 across 9 ATS), JSON/XML feeds (8) & public RSS feeds (7 active)
├── apps_script_webhook.gs         # Google Sheets idempotent upsert webhook (Apps Script)
├── profile.example.md             # Candidate profile template (copy to gitignored profile.md)
├── .env.example                   # Environment, Jooble API, Gmail IMAP & threshold configuration
├── requirements.txt               # Core dependencies (httpx, pydantic, google-genai, python-dotenv)
├── systemd/
│   ├── job-scout.service          # Oneshot user service (Nice=10, MemoryMax=512M)
│   └── job-scout.timer            # 5x daily schedule (08:00, 12:00, 15:00, 18:00, 22:00)
├── tests/                         # Pytest unit test suite (filters, db, notify, scorer, sources, email_alerts, cli)
└── src/job_scout/
    ├── __main__.py                # Module entrypoint (python -m job_scout)
    ├── main.py                    # CLI orchestration & flags (`job-scout`)
    ├── config.py                  # Settings dataclass & .env loader
    ├── models.py                  # JobPosting dataclass & Pydantic evaluation schemas
    ├── sources.py                 # Concurrent async httpx collectors (9 ATS + 8 JSON/XML/HN + RSS + Jooble API)
    ├── email_alerts.py            # Opt-in read-only Gmail IMAP job-alert ingestion (LinkedIn/Kariyer/Indeed/Jooble/İŞKUR)
    ├── filters.py                 # Freshness, seniority, role, experience, geo filters & pre-scoring
    ├── db.py                      # SQLite schema, deduplication & query helpers
    ├── scorer.py                  # Batched Gemini evaluator with key validation & 429/5xx retry
    └── notify.py                  # Markdown/CSV reports, ntfy, Google Sheets, SMTP & Uptime Kuma
```
