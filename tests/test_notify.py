from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from job_scout.config import Settings
from job_scout.models import JobEvaluation, JobPosting
from job_scout.notify import (
    push_to_google_sheets,
    send_email_digest,
    send_ntfy_summary,
    write_reports,
)


def _make_settings(tmp_path: Path, **overrides) -> Settings:
    base = dict(
        gemini_api_key="",
        gemini_model="gemini-3.5-flash-lite",
        ntfy_url="http://127.0.0.1:8108/job-scout",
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
        base_dir=tmp_path,
        db_path=tmp_path / "test_job_scout.db",
        reports_dir=tmp_path / "reports",
        profile_path=tmp_path / "profile.md",
        companies_path=tmp_path / "companies.json",
    )
    base.update(overrides)
    return Settings(**base)


def _job(ext_id: str, pre_score: int = 80, tier: str = "Katman 1 (Global/EU Remote & Visa)") -> JobPosting:
    return JobPosting(
        source="greenhouse",
        external_id=ext_id,
        company="TestCo",
        title=f"Junior ML Engineer {ext_id}",
        location="Remote",
        url=f"https://example.com/{ext_id}",
        description="",
        tier=tier,
        pre_score=pre_score,
        freshness_tag="<24h",
    )


def test_send_ntfy_handles_single_word_tier_without_index_error(tmp_path: Path) -> None:
    job = _job("42", pre_score=80, tier="Red")
    ev = JobEvaluation(
        job_key=job.job_key,
        score=80,
        tier="Red",
        junior_friendly=True,
        visa_or_relocation_signal="none",
        match_reason="ok",
        gap_or_risk="none",
        highlight_projects=[],
        followup_draft="",
    )
    mock_resp = MagicMock(status_code=200)
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = mock_resp

    with patch("job_scout.notify.httpx.Client", return_value=mock_client):
        notified = send_ntfy_summary([job], {job.job_key: ev}, {"total_fetched": 1, "kept": 1}, _make_settings(tmp_path))
    assert notified == [job.job_key]


def test_send_ntfy_marks_all_qualifying_hits_beyond_top_5(tmp_path: Path) -> None:
    jobs = [_job(str(i), pre_score=70 + i) for i in range(7)]
    mock_resp = MagicMock(status_code=200)
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = mock_resp

    with patch("job_scout.notify.httpx.Client", return_value=mock_client):
        notified = send_ntfy_summary(jobs, {}, {"total_fetched": 7, "kept": 7}, _make_settings(tmp_path))

    assert len(notified) == 7
    assert set(notified) == {j.job_key for j in jobs}
    sent_body = mock_client.__enter__.return_value.post.call_args.kwargs["content"].decode("utf-8")
    assert "+2 ilan daha" in sent_body


def test_send_ntfy_swallows_network_error_and_non_2xx(tmp_path: Path) -> None:
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.side_effect = RuntimeError("connection refused")
    with patch("job_scout.notify.httpx.Client", return_value=mock_client):
        notified = send_ntfy_summary([_job("1")], {}, {"total_fetched": 5, "kept": 1}, _make_settings(tmp_path))
    assert notified == []

    bad_resp = MagicMock(status_code=503)
    mock_client2 = MagicMock()
    mock_client2.__enter__.return_value.post.return_value = bad_resp
    with patch("job_scout.notify.httpx.Client", return_value=mock_client2):
        notified2 = send_ntfy_summary([_job("1")], {}, {"total_fetched": 5, "kept": 1}, _make_settings(tmp_path))
    assert notified2 == []


def test_sheets_webhook_checks_ok_flag_on_http_200(tmp_path: Path) -> None:
    job = _job("99", pre_score=75)
    red_job = _job("100", pre_score=80, tier="Red")
    low_job = _job("101", pre_score=30)

    bad_resp = MagicMock(status_code=200, text='{"ok":false,"error":"unauthorized"}')
    bad_resp.json.return_value = {"ok": False, "error": "unauthorized"}
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = bad_resp

    with patch("job_scout.notify.httpx.Client", return_value=mock_client):
        pushed = push_to_google_sheets([job, red_job, low_job], {}, _make_settings(tmp_path))
    assert pushed == 0

    ok_resp = MagicMock(status_code=200, text='{"ok":true}')
    ok_resp.json.return_value = {"ok": True}
    mock_client.__enter__.return_value.post.return_value = ok_resp
    with patch("job_scout.notify.httpx.Client", return_value=mock_client):
        pushed_ok = push_to_google_sheets([job, red_job, low_job], {}, _make_settings(tmp_path))
    assert pushed_ok == 1


def test_email_digest_sends_when_configured_independently_of_ntfy(tmp_path: Path) -> None:
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir(parents=True)
    md_path, csv_path = write_reports([_job("1", pre_score=82)], {}, reports_dir)
    assert md_path.is_file()
    assert csv_path.is_file()

    settings = _make_settings(
        tmp_path,
        ntfy_url="",
        smtp_user="sender@example.com",
        smtp_app_password="app-password",
        digest_to_email="dest@example.com",
    )
    mock_smtp = MagicMock()
    with patch("job_scout.notify.smtplib.SMTP", return_value=mock_smtp):
        send_email_digest(md_path, settings, hit_count=1)
    mock_smtp.__enter__.return_value.send_message.assert_called_once()
