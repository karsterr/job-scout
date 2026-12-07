from __future__ import annotations

import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from job_scout.config import Settings
from job_scout.models import BatchEvaluationResponse, JobEvaluation, JobPosting
from job_scout.scorer import (
    _call_with_retry,
    score_jobs_with_gemini,
    validate_batch_evaluations,
)


def _make_settings(tmp_path: Path, **overrides) -> Settings:
    base = dict(
        gemini_api_key="test-key",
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
        smtp_user="",
        smtp_app_password="",
        digest_to_email="",
        base_dir=tmp_path,
        db_path=tmp_path / "test.db",
        reports_dir=tmp_path / "reports",
        profile_path=tmp_path / "profile.md",
        companies_path=tmp_path / "companies.json",
    )
    base.update(overrides)
    return Settings(**base)


def _job(ext_id: str) -> JobPosting:
    return JobPosting(
        source="greenhouse",
        external_id=ext_id,
        company="Acme",
        title="Junior AI Engineer",
        location="Remote",
        url=f"https://example.com/{ext_id}",
        description="Python PyTorch FastAPI",
        tier="Katman 1 (Global/EU Remote & Visa)",
        pre_score=75,
        freshness_tag="<24h",
    )


def _eval(job_key: str, score: int = 85) -> JobEvaluation:
    return JobEvaluation(
        job_key=job_key,
        score=score,
        tier="Katman 1 (Global/EU Remote & Visa)",
        junior_friendly=True,
        visa_or_relocation_signal="Remote EMEA",
        match_reason="Good fit",
        gap_or_risk="None",
        highlight_projects=["job-scout"],
        followup_draft="Hi!",
    )


def test_missing_profile_falls_back_gracefully(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, profile_path=tmp_path / "does_not_exist.md")
    result = score_jobs_with_gemini([_job("1")], settings)
    assert result == []


def test_validate_batch_evaluations_drops_unknown_and_duplicate_keys() -> None:
    j1 = _job("1")
    j2 = _job("2")
    evals = [
        _eval(j1.job_key, 88),
        _eval(j1.job_key, 91),  # duplicate
        _eval("greenhouse:hallucinated:999", 99),  # not in batch
        _eval(j2.job_key, 77),
    ]
    valid = validate_batch_evaluations(evals, [j1, j2])
    assert [(e.job_key, e.score) for e in valid] == [(j1.job_key, 88), (j2.job_key, 77)]


def test_call_with_retry_handles_transient_429_and_503() -> None:
    class FakeAPIError(Exception):
        def __init__(self, msg: str, status_code: int):
            super().__init__(msg)
            self.status_code = status_code

    calls = 0
    sleeps: list[float] = []

    def flaky():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise FakeAPIError("429 Too Many Requests", 429)
        if calls == 2:
            raise FakeAPIError("503 Service Unavailable", 503)
        return "ok"

    result = _call_with_retry(flaky, max_retries=3, base_delay=0.1, sleep_fn=sleeps.append)
    assert result == "ok"
    assert calls == 3
    assert len(sleeps) == 2
    assert sleeps[1] >= sleeps[0]


def test_call_with_retry_does_not_retry_non_transient_errors() -> None:
    class AuthError(Exception):
        status_code = 401

    calls = 0
    sleeps: list[float] = []

    def bad_auth():
        nonlocal calls
        calls += 1
        raise AuthError("Unauthorized")

    with pytest.raises(AuthError):
        _call_with_retry(bad_auth, max_retries=3, base_delay=0.1, sleep_fn=sleeps.append)
    assert calls == 1
    assert sleeps == []


def test_score_jobs_retries_transient_error_and_validates_keys(tmp_path: Path) -> None:
    profile = tmp_path / "profile.md"
    profile.write_text("Junior AI/ML & Python Engineer in Turkey.", encoding="utf-8")
    settings = _make_settings(tmp_path, profile_path=profile)

    j1 = _job("1")
    payload = BatchEvaluationResponse(
        evaluations=[
            _eval(j1.job_key, 84),
            _eval("greenhouse:fake:404", 99),
        ]
    ).model_dump_json()

    attempts = {"n": 0}

    def fake_create(**kwargs):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("HTTP 429 RESOURCE_EXHAUSTED")
        resp = MagicMock()
        resp.output_text = payload
        return resp

    fake_client = MagicMock()
    fake_client.interactions.create.side_effect = fake_create

    fake_genai = types.SimpleNamespace(Client=MagicMock(return_value=fake_client))
    fake_google = types.ModuleType("google")
    fake_google.genai = fake_genai  # type: ignore[attr-defined]

    with patch.dict(sys.modules, {"google": fake_google, "google.genai": fake_genai}):
        evals = score_jobs_with_gemini([j1], settings, max_retries=2, base_delay=0.0, sleep_fn=lambda _: None)

    assert attempts["n"] == 2
    assert len(evals) == 1
    assert evals[0].job_key == j1.job_key
    assert evals[0].score == 84
