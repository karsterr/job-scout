from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, List, Set

from .models import JobEvaluation, JobPosting


SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    job_key TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT NOT NULL,
    url TEXT NOT NULL,
    published_at TEXT,
    first_seen_at TEXT NOT NULL,
    tier TEXT,
    freshness_tag TEXT,
    is_remote INTEGER DEFAULT 0,
    visa_sponsorship INTEGER DEFAULT 0,
    pre_score INTEGER DEFAULT 0,
    ai_score INTEGER,
    ai_json TEXT,
    notified_at TEXT,
    status TEXT DEFAULT 'new'
);
CREATE INDEX IF NOT EXISTS idx_jobs_first_seen ON jobs(first_seen_at);
CREATE INDEX IF NOT EXISTS idx_jobs_score ON jobs(ai_score, pre_score);
"""


class JobDB:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def existing_keys(self) -> Set[str]:
        rows = self.conn.execute("SELECT job_key FROM jobs").fetchall()
        return {r["job_key"] for r in rows}

    def insert_new_jobs(self, jobs: Iterable[JobPosting]) -> List[JobPosting]:
        seen = self.existing_keys()
        now = datetime.now(timezone.utc).isoformat()
        inserted: List[JobPosting] = []
        for job in jobs:
            if job.job_key in seen:
                continue
            self.conn.execute(
                """
                INSERT INTO jobs (
                    job_key, source, company, title, location, url,
                    published_at, first_seen_at, tier, freshness_tag,
                    is_remote, visa_sponsorship, pre_score
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job.job_key,
                    job.source,
                    job.company,
                    job.title,
                    job.location,
                    job.url,
                    job.published_at.isoformat() if job.published_at else None,
                    now,
                    job.tier,
                    job.freshness_tag,
                    1 if job.is_remote else 0,
                    1 if job.visa_sponsorship else 0,
                    job.pre_score,
                ),
            )
            seen.add(job.job_key)
            inserted.append(job)
        self.conn.commit()
        return inserted

    def save_evaluations(self, evaluations: Iterable[JobEvaluation]) -> None:
        for ev in evaluations:
            self.conn.execute(
                "UPDATE jobs SET ai_score = ?, tier = ?, ai_json = ? WHERE job_key = ?",
                (ev.score, ev.tier, ev.model_dump_json(), ev.job_key),
            )
        self.conn.commit()

    def mark_notified(self, job_keys: Iterable[str]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        for k in job_keys:
            self.conn.execute("UPDATE jobs SET notified_at = ? WHERE job_key = ?", (now, k))
        self.conn.commit()

    def top_recent(self, limit: int = 25) -> List[sqlite3.Row]:
        return self.conn.execute(
            """
            SELECT * FROM jobs
            ORDER BY COALESCE(ai_score, pre_score) DESC, first_seen_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    def summary_counts(self) -> dict:
        total = self.conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        ai_scored = self.conn.execute("SELECT COUNT(*) FROM jobs WHERE ai_score IS NOT NULL").fetchone()[0]
        high = self.conn.execute("SELECT COUNT(*) FROM jobs WHERE COALESCE(ai_score, pre_score) >= 75").fetchone()[0]
        return {"total_stored": total, "ai_scored": ai_scored, "score_75_plus": high}
