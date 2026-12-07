from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from job_scout.config import Settings, load_settings
from job_scout.main import main
from job_scout.models import JobPosting


def test_dry_run_does_not_create_db_or_data_dir(tmp_path: Path) -> None:
    settings = load_settings(base_dir=tmp_path, create_dirs=False)
    sample_job = JobPosting(
        source="greenhouse",
        external_id="1",
        company="TestCo",
        title="Junior Python Engineer",
        location="Remote, EMEA",
        url="https://example.com/1",
        description="Python FastAPI",
        published_at=datetime.now(timezone.utc),
        is_remote=True,
        tags=["emea-remote"],
    )

    with (
        patch("job_scout.main.load_settings", return_value=settings),
        patch("job_scout.main.collect_all", return_value=[sample_job]),
    ):
        rc = main(["--dry-run"])

    assert rc == 0
    assert not settings.db_path.exists()
    assert not (tmp_path / "data").exists()


def test_main_triggers_email_digest_even_when_ntfy_disabled(tmp_path: Path) -> None:
    reports_dir = tmp_path / "data" / "reports"
    reports_dir.mkdir(parents=True)
    settings = Settings(
        base_dir=tmp_path,
        companies_path=tmp_path / "companies.json",
        profile_path=tmp_path / "profile.md",
        db_path=tmp_path / "data" / "job_scout.db",
        reports_dir=reports_dir,
        gemini_api_key="",
        gemini_model="gemini-3.5-flash-lite",
        ntfy_url="",
        uptime_kuma_push_url="",
        sheets_webhook_url="",
        sheets_webhook_token="",
        max_job_age_days=21,
        min_notify_score=65,
        min_sheets_score=45,
        max_ai_score_per_run=35,
        ai_batch_size=5,
        smtp_host="smtp.gmail.com",
        smtp_port=587,
        smtp_user="sender@example.com",
        smtp_app_password="secret",
        digest_to_email="dest@example.com",
    )
    high_job = JobPosting(
        source="greenhouse",
        external_id="high-1",
        company="Acme",
        title="Junior ML Engineer",
        location="Remote, EMEA",
        url="https://example.com/high-1",
        description="Python PyTorch FastAPI Docker Linux SQL PostgreSQL",
        published_at=datetime.now(timezone.utc),
        is_remote=True,
        visa_sponsorship=True,
        tags=["emea-remote"],
    )

    email_mock = MagicMock()
    with (
        patch("job_scout.main.load_settings", return_value=settings),
        patch("job_scout.main.collect_all", return_value=[high_job]),
        patch("job_scout.main.send_email_digest", email_mock),
    ):
        rc = main(["--no-ai"])

    assert rc == 0
    email_mock.assert_called_once()
    _, _, hit_count = email_mock.call_args.args
    assert hit_count == 1
