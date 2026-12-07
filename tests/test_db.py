from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from job_scout.db import JobDB
from job_scout.models import JobEvaluation, JobPosting


def _job(ext_id: str, pre_score: int = 70) -> JobPosting:
    return JobPosting(
        source="greenhouse",
        external_id=ext_id,
        company="Acme",
        title=f"Junior ML Engineer {ext_id}",
        location="Remote",
        url=f"https://example.com/{ext_id}",
        description="Python PyTorch",
        published_at=datetime.now(timezone.utc),
        is_remote=True,
        visa_sponsorship=True,
        tier="Katman 1 (Global/EU Remote & Visa)",
        pre_score=pre_score,
        freshness_tag="<24h",
    )


def test_db_idempotent_insert_and_evaluation_upsert(tmp_path: Path) -> None:
    db = JobDB(tmp_path / "test.db")
    try:
        j1 = _job("1", pre_score=65)
        j2 = _job("2", pre_score=80)

        inserted1 = db.insert_new_jobs([j1, j2])
        assert [j.external_id for j in inserted1] == ["1", "2"]

        # Re-inserting existing jobs returns empty list (idempotent)
        inserted2 = db.insert_new_jobs([j1, j2])
        assert inserted2 == []

        # Mixed batch inserts only the truly new job
        j3 = _job("3", pre_score=72)
        inserted3 = db.insert_new_jobs([j2, j3])
        assert [j.external_id for j in inserted3] == ["3"]

        # Save AI evaluation updates ai_score & tier
        ev = JobEvaluation(
            job_key=j1.job_key,
            score=92,
            tier="Katman 1 (Global/EU Remote & Visa)",
            junior_friendly=True,
            visa_or_relocation_signal="Visa sponsored",
            match_reason="Strong PyTorch fit.",
            gap_or_risk="None",
            highlight_projects=["aquatrade-mlops"],
            followup_draft="Hi team!",
        )
        db.save_evaluations([ev])
        db.mark_notified([j1.job_key])

        top = db.top_recent(10)
        assert top[0]["job_key"] == j1.job_key
        assert top[0]["ai_score"] == 92
        assert top[0]["notified_at"] is not None

        counts = db.summary_counts()
        assert counts == {"total_stored": 3, "ai_scored": 1, "score_75_plus": 2}
    finally:
        db.close()
