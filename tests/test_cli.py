from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from job_scout.config import Settings, load_settings
from job_scout.db import JobDB
from job_scout.main import _extract_external_id, main
from job_scout.models import JobEvaluation, JobPosting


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


def test_extract_external_id_preserves_composite_source_and_colons() -> None:
    cases = [
        ("greenhouse", "Acme", "12345"),
        ("rss:weworkremotely", "Acme", "abc123def456"),
        ("rss:remote-eu", "Foo: Bar Inc", "urn:job:9988"),
        ("email:linkedin", "Anatolia Labs", "4123456789"),
    ]
    for source, company, ext_id in cases:
        posting = JobPosting(
            source=source,
            external_id=ext_id,
            company=company,
            title="Junior Engineer",
            location="Remote",
            url="https://example.com/job",
            description="",
        )
        recovered = _extract_external_id(posting.job_key, source, company)
        assert recovered == ext_id
        rebuilt = JobPosting(
            source=source,
            external_id=recovered,
            company=company,
            title="Junior Engineer",
            location="Remote",
            url="https://example.com/job",
            description="",
        )
        assert rebuilt.job_key == posting.job_key


def test_push_stored_preserves_rss_composite_job_keys_and_evaluations(tmp_path: Path) -> None:
    reports_dir = tmp_path / "data" / "reports"
    reports_dir.mkdir(parents=True)
    db_path = tmp_path / "data" / "job_scout.db"
    settings = Settings(
        base_dir=tmp_path,
        companies_path=tmp_path / "companies.json",
        profile_path=tmp_path / "profile.md",
        db_path=db_path,
        reports_dir=reports_dir,
        gemini_api_key="",
        gemini_model="gemini-3.5-flash-lite",
        ntfy_url="",
        uptime_kuma_push_url="",
        sheets_webhook_url="https://example.com/webhook",
        sheets_webhook_token="secret",
        max_job_age_days=21,
        min_notify_score=65,
        min_sheets_score=45,
        max_ai_score_per_run=35,
        ai_batch_size=5,
        smtp_host="smtp.gmail.com",
        smtp_port=587,
        smtp_user="",
        smtp_app_password="",
        digest_to_email="",
    )

    rss_job = JobPosting(
        source="rss:weworkremotely",
        external_id="a1b2c3d4e5f6",
        company="RemoteCo",
        title="Junior Python Developer",
        location="Worldwide",
        url="https://weworkremotely.com/jobs/1",
        description="Python",
        is_remote=True,
        tier="Katman 1 (Global/EU Remote & Visa)",
        pre_score=78,
        freshness_tag="<24h",
    )
    gh_job = JobPosting(
        source="greenhouse",
        external_id="42",
        company="Acme",
        title="Junior ML Engineer",
        location="Remote",
        url="https://example.com/42",
        description="PyTorch",
        is_remote=True,
        tier="Katman 1 (Global/EU Remote & Visa)",
        pre_score=72,
        freshness_tag="<48h",
    )
    rss_eval = JobEvaluation(
        job_key=rss_job.job_key,
        score=89,
        tier="Katman 1 (Global/EU Remote & Visa)",
        junior_friendly=True,
        visa_or_relocation_signal="Remote worldwide",
        match_reason="Harika uyum",
        gap_or_risk="Yok",
        highlight_projects=["job-scout"],
        followup_draft="Merhaba!",
    )

    db = JobDB(db_path)
    try:
        db.insert_new_jobs([rss_job, gh_job])
        db.save_evaluations([rss_eval])
    finally:
        db.close()

    push_mock = MagicMock(return_value=2)
    with (
        patch("job_scout.main.load_settings", return_value=settings),
        patch("job_scout.main.push_to_google_sheets", push_mock),
    ):
        rc = main(["--push-stored"])

    assert rc == 0
    push_mock.assert_called_once()
    stored_jobs, eval_map, _ = push_mock.call_args.args
    pushed_keys = {j.job_key for j in stored_jobs}
    assert pushed_keys == {rss_job.job_key, gh_job.job_key}
    assert rss_job.job_key in eval_map
    assert eval_map[rss_job.job_key].score == 89
