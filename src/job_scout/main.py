from __future__ import annotations

import argparse
import logging
import sys

from .config import load_settings
from .db import JobDB
from .email_alerts import fetch_email_alert_jobs
from .filters import classify_and_filter
from .notify import (
    ping_uptime_kuma,
    push_to_google_sheets,
    send_email_digest,
    send_ntfy_summary,
    write_reports,
)
from .scorer import score_jobs_with_gemini
from .sources import collect_all


def setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _extract_external_id(job_key: str, source: str, company: str) -> str:
    """Extract external_id from a stored job_key, preserving composite source keys like rss:<slug>."""
    expected_prefix = f"{source}:{company.lower().strip()}:"
    if job_key.startswith(expected_prefix):
        return job_key[len(expected_prefix) :]
    source_prefix = f"{source}:"
    if job_key.startswith(source_prefix):
        return job_key[len(source_prefix) :].split(":", 1)[-1]
    return job_key.split(":", 2)[-1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="job-scout HITL job discovery pipeline")
    parser.add_argument("--dry-run", action="store_true", help="Do not write DB or send notifications")
    parser.add_argument("--no-notify", action="store_true", help="Skip ntfy/email notifications")
    parser.add_argument("--no-ai", action="store_true", help="Skip Gemini API scoring even if key is set")
    parser.add_argument("--push-stored", action="store_true", help="Push top stored DB jobs to Google Sheets webhook")
    parser.add_argument("--stats", action="store_true", help="Print DB stats and top stored jobs, then exit")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    setup_logging(args.verbose)
    logger = logging.getLogger("job_scout")
    settings = load_settings(create_dirs=not args.dry_run)

    if args.dry_run:
        raw_jobs = list(
            collect_all(
                settings.companies_path,
                jooble_api_key=settings.jooble_api_key,
                jooble_queries=settings.jooble_queries,
            )
        )
        raw_jobs.extend(fetch_email_alert_jobs(settings))
        filtered, stats = classify_and_filter(raw_jobs, max_age_days=settings.max_job_age_days)
        logger.info("Filter stats: %s", stats)
        print("Filter stats:", stats)
        for j in filtered[:15]:
            print(f"[{j.pre_score:3d}] {j.tier} | {j.freshness_tag:7s} | {j.company} — {j.title} ({j.location}) | {j.url}")
        return 0

    db = JobDB(settings.db_path)
    try:
        if args.stats:
            print("DB stats:", db.summary_counts())
            for r in db.top_recent(15):
                sc = r["ai_score"] if r["ai_score"] is not None else r["pre_score"]
                print(f"[{sc:3d}] {r['tier']} | {r['freshness_tag']:7s} | {r['company']} — {r['title']} | {r['url']}")
            return 0

        if args.push_stored:
            from .models import JobEvaluation, JobPosting
            rows = db.top_recent(25)
            stored_jobs, eval_map = [], {}
            for r in rows:
                j = JobPosting(
                    source=r["source"],
                    external_id=_extract_external_id(r["job_key"], r["source"], r["company"]),
                    company=r["company"],
                    title=r["title"],
                    location=r["location"],
                    url=r["url"],
                    description="",
                    is_remote=bool(r["is_remote"]),
                    visa_sponsorship=bool(r["visa_sponsorship"]),
                    tier=r["tier"] or "",
                    pre_score=r["pre_score"] or 0,
                    freshness_tag=r["freshness_tag"] or "",
                )
                stored_jobs.append(j)
                if r["ai_json"]:
                    ev = JobEvaluation.model_validate_json(r["ai_json"])
                    eval_map[j.job_key] = ev
            pushed = push_to_google_sheets(stored_jobs, eval_map, settings)
            print(f"Pushed {pushed} stored rows to Google Sheets webhook.")
            return 0

        raw_jobs = list(
            collect_all(
                settings.companies_path,
                jooble_api_key=settings.jooble_api_key,
                jooble_queries=settings.jooble_queries,
            )
        )
        raw_jobs.extend(fetch_email_alert_jobs(settings))
        filtered, stats = classify_and_filter(raw_jobs, max_age_days=settings.max_job_age_days)
        logger.info("Filter stats: %s", stats)

        new_jobs = db.insert_new_jobs(filtered)
        logger.info("New unique jobs inserted: %d (out of %d filtered)", len(new_jobs), len(filtered))

        eval_map = {}
        if new_jobs and not args.no_ai:
            evals = score_jobs_with_gemini(new_jobs, settings)
            if evals:
                db.save_evaluations(evals)
                eval_map = {e.job_key: e for e in evals}

        md_path, csv_path = write_reports(new_jobs, eval_map, settings.reports_dir)
        logger.info("Reports written: %s and %s", md_path, csv_path)

        pushed_sheets = push_to_google_sheets(new_jobs, eval_map, settings)
        if pushed_sheets:
            logger.info("Pushed %d new rows to Google Sheets", pushed_sheets)

        if not args.no_notify:
            notified = send_ntfy_summary(new_jobs, eval_map, stats, settings)
            if notified:
                db.mark_notified(notified)
            high_score_count = sum(
                1 for j in new_jobs
                if (eval_map[j.job_key].score if j.job_key in eval_map else j.pre_score) >= settings.min_notify_score
            )
            send_email_digest(md_path, settings, high_score_count)

        ping_uptime_kuma(settings, msg=f"OK fetched={stats['total_fetched']} new={len(new_jobs)}")
        logger.info("Run complete. DB summary: %s", db.summary_counts())
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
