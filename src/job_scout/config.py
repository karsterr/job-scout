from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    base_dir: Path
    companies_path: Path
    profile_path: Path
    db_path: Path
    reports_dir: Path
    gemini_api_key: str
    gemini_model: str
    ntfy_url: str
    uptime_kuma_push_url: str
    sheets_webhook_url: str
    sheets_webhook_token: str
    max_job_age_days: int
    min_notify_score: int
    min_sheets_score: int
    max_ai_score_per_run: int
    ai_batch_size: int
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_app_password: str
    digest_to_email: str


def load_settings(base_dir: Path | None = None, *, create_dirs: bool = True) -> Settings:
    root = (base_dir or Path(__file__).resolve().parents[2]).resolve()
    load_dotenv(root / ".env")
    data_dir = root / "data"
    reports_dir = data_dir / "reports"
    if create_dirs:
        data_dir.mkdir(parents=True, exist_ok=True)
        reports_dir.mkdir(parents=True, exist_ok=True)

    return Settings(
        base_dir=root,
        companies_path=root / "companies.json",
        profile_path=root / "profile.md",
        db_path=data_dir / "job_scout.db",
        reports_dir=reports_dir,
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip(),
        ntfy_url=os.getenv("NTFY_URL", "http://127.0.0.1:8108/job-scout").strip(),
        uptime_kuma_push_url=os.getenv("UPTIME_KUMA_PUSH_URL", "").strip(),
        sheets_webhook_url=os.getenv("SHEETS_WEBHOOK_URL", "").strip(),
        sheets_webhook_token=os.getenv("SHEETS_WEBHOOK_TOKEN", "").strip(),
        max_job_age_days=int(os.getenv("MAX_JOB_AGE_DAYS", "21")),
        min_notify_score=int(os.getenv("MIN_NOTIFY_SCORE", "65")),
        min_sheets_score=int(os.getenv("MIN_SHEETS_SCORE", "45")),
        max_ai_score_per_run=int(os.getenv("MAX_AI_SCORE_PER_RUN", "35")),
        ai_batch_size=int(os.getenv("AI_BATCH_SIZE", "5")),
        smtp_host=os.getenv("SMTP_HOST", "smtp.gmail.com").strip(),
        smtp_port=int(os.getenv("SMTP_PORT", "587")),
        smtp_user=os.getenv("SMTP_USER", "").strip(),
        smtp_app_password=os.getenv("SMTP_APP_PASSWORD", "").strip(),
        digest_to_email=os.getenv("DIGEST_TO_EMAIL", "").strip(),
    )
