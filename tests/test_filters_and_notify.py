from __future__ import annotations

import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from job_scout.config import Settings
from job_scout.filters import classify_and_filter, is_us_location
from job_scout.models import JobEvaluation, JobPosting
from job_scout.notify import push_to_google_sheets, send_ntfy_summary


def _make_settings(**overrides) -> Settings:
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
        max_ai_score_per_run=20,
        ai_batch_size=5,
        smtp_host="smtp.gmail.com",
        smtp_port=587,
        smtp_user="",
        smtp_app_password="",
        digest_to_email="",
        base_dir=Path("/tmp"),
        db_path=Path("/tmp/test_job_scout.db"),
        reports_dir=Path("/tmp"),
        profile_path=Path("/tmp/profile.md"),
        companies_path=Path("/tmp/companies.json"),
    )
    base.update(overrides)
    return Settings(**base)


class FilterTests(unittest.TestCase):
    def test_german_locations_not_flagged_as_us(self) -> None:
        self.assertFalse(is_us_location("Berlin, DE"))
        self.assertFalse(is_us_location("Munich, DE"))
        self.assertFalse(is_us_location("Remote, DE"))
        self.assertFalse(is_us_location("Frankfurt, Germany"))
        self.assertFalse(is_us_location("Remote, or hybrid (EU)"))
        self.assertFalse(is_us_location("Bengaluru, IN"))

    def test_us_locations_still_detected(self) -> None:
        self.assertTrue(is_us_location("Austin, TX"))
        self.assertTrue(is_us_location("San Francisco, CA"))
        self.assertTrue(is_us_location("Wilmington, DE"))
        self.assertTrue(is_us_location("Wilmington, DE, USA"))
        self.assertTrue(is_us_location("Remote, NY"))

    def test_classify_keeps_berlin_de_with_visa(self) -> None:
        job = JobPosting(
            source="arbeitnow",
            external_id="1",
            company="AcmeAI",
            title="Junior AI Engineer",
            location="Berlin, DE",
            url="https://example.com/1",
            description="Python PyTorch role with visa sponsorship and relocation package.",
            published_at=datetime.now(timezone.utc),
            is_remote=True,
        )
        kept, stats = classify_and_filter([job], max_age_days=21)
        self.assertEqual(stats["dropped_us_only"], 0)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].tier, "Katman 1 (Global/EU Remote & Visa)")


class NotifyTests(unittest.TestCase):
    def test_send_ntfy_handles_single_word_tier_without_index_error(self) -> None:
        job = JobPosting(
            source="greenhouse",
            external_id="42",
            company="TestCo",
            title="Junior ML Engineer",
            location="Remote",
            url="https://example.com/42",
            description="",
            tier="Red",
            pre_score=80,
            freshness_tag="<24h",
        )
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
            notified = send_ntfy_summary([job], {job.job_key: ev}, {"total_fetched": 1, "kept": 1}, _make_settings())
        self.assertEqual(notified, [job.job_key])

    def test_send_ntfy_swallows_network_error(self) -> None:
        mock_client = MagicMock()
        mock_client.__enter__.return_value.post.side_effect = RuntimeError("connection refused")
        with patch("job_scout.notify.httpx.Client", return_value=mock_client):
            notified = send_ntfy_summary([], {}, {"total_fetched": 5, "kept": 0}, _make_settings())
        self.assertEqual(notified, [])

    def test_sheets_webhook_checks_ok_flag_on_http_200(self) -> None:
        job = JobPosting(
            source="lever",
            external_id="99",
            company="TestCo",
            title="Junior Python Engineer",
            location="Remote",
            url="https://example.com/99",
            description="",
            tier="Katman 1 (Global/EU Remote & Visa)",
            pre_score=75,
            freshness_tag="<24h",
        )
        bad_resp = MagicMock(status_code=200, text='{"ok":false,"error":"unauthorized"}')
        bad_resp.json.return_value = {"ok": False, "error": "unauthorized"}
        mock_client = MagicMock()
        mock_client.__enter__.return_value.post.return_value = bad_resp

        with patch("job_scout.notify.httpx.Client", return_value=mock_client):
            pushed = push_to_google_sheets([job], {}, _make_settings())
        self.assertEqual(pushed, 0)


if __name__ == "__main__":
    unittest.main()
