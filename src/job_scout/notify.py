from __future__ import annotations

import csv
import logging
import smtplib
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Dict, List
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from .config import Settings
from .models import JobEvaluation, JobPosting

logger = logging.getLogger(__name__)

_FORMULA_TRIGGERS = ("=", "+", "-", "@", "\t", "\r")


def sanitize_spreadsheet_cell(value: object) -> str:
    """Neutralize spreadsheet formula injection (CWE-1236) in text cells."""
    if value is None:
        return ""
    text = str(value)
    if not text:
        return text
    stripped = text.lstrip()
    leading_ws = text[: len(text) - len(stripped)]
    if (
        text[0] in _FORMULA_TRIGGERS
        or (stripped and stripped[0] in _FORMULA_TRIGGERS)
        or "\t" in leading_ws
        or "\r" in leading_ws
    ):
        return f"'{text}"
    return text


def write_reports(
    jobs: List[JobPosting],
    eval_map: Dict[str, JobEvaluation],
    reports_dir: Path,
) -> tuple[Path, Path]:
    today = datetime.now().strftime("%Y-%m-%d")
    md_path = reports_dir / f"{today}.md"
    csv_path = reports_dir / "latest.csv"

    def effective_score(j: JobPosting) -> int:
        ev = eval_map.get(j.job_key)
        return ev.score if ev else j.pre_score

    ranked = sorted(jobs, key=effective_score, reverse=True)

    # Markdown digest
    lines = [
        f"# job-scout Raporu — {today}",
        f"Toplam yeni aday: **{len(ranked)}** | AI Puanlı: **{len(eval_map)}**\n",
    ]
    for j in ranked[:25]:
        ev = eval_map.get(j.job_key)
        sc = ev.score if ev else j.pre_score
        tier = ev.tier if ev else j.tier
        tag = "AI" if ev else "Pre"
        visa = " · Visa/Reloc" if j.visa_sponsorship else ""
        lines.append(f"## [{sc} ({tag})] {j.company} — {j.title}")
        lines.append(f"- **Katman:** {tier} | **Konum:** {j.location or 'Remote'} | **Tazelik:** {j.freshness_tag}{visa}")
        lines.append(f"- **Link:** {j.url}")
        if ev:
            lines.append(f"- **Uyum:** {ev.match_reason}")
            lines.append(f"- **Risk/Boşluk:** {ev.gap_or_risk}")
            lines.append(f"- **Öne Çıkarılacak Projeler:** {', '.join(ev.highlight_projects)}")
            lines.append(f"- **Follow-up Taslağı:** {ev.followup_draft}")
        lines.append("")

    md_path.write_text("\n".join(lines), encoding="utf-8")

    # CSV (Google Sheets ready)
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([
            "date", "score", "score_type", "tier", "freshness", "visa_signal",
            "company", "title", "location", "source", "url",
            "match_reason", "gap_or_risk", "highlight_projects", "followup_draft",
        ])
        for j in ranked:
            ev = eval_map.get(j.job_key)
            writer.writerow([
                today,
                ev.score if ev else j.pre_score,
                "gemini" if ev else "heuristic",
                sanitize_spreadsheet_cell(ev.tier if ev else j.tier),
                sanitize_spreadsheet_cell(j.freshness_tag),
                sanitize_spreadsheet_cell(
                    ev.visa_or_relocation_signal if ev else ("yes" if j.visa_sponsorship else "")
                ),
                sanitize_spreadsheet_cell(j.company),
                sanitize_spreadsheet_cell(j.title),
                sanitize_spreadsheet_cell(j.location),
                sanitize_spreadsheet_cell(j.source),
                sanitize_spreadsheet_cell(j.url),
                sanitize_spreadsheet_cell(ev.match_reason if ev else ""),
                sanitize_spreadsheet_cell(ev.gap_or_risk if ev else ""),
                sanitize_spreadsheet_cell(", ".join(ev.highlight_projects) if ev else ""),
                sanitize_spreadsheet_cell(ev.followup_draft if ev else ""),
            ])

    return md_path, csv_path


def send_ntfy_summary(
    jobs: List[JobPosting],
    eval_map: Dict[str, JobEvaluation],
    stats: dict,
    settings: Settings,
) -> List[str]:
    if not settings.ntfy_url:
        return []

    def score_of(j: JobPosting) -> int:
        ev = eval_map.get(j.job_key)
        return ev.score if ev else j.pre_score

    top_hits = [j for j in jobs if score_of(j) >= settings.min_notify_score]
    top_hits.sort(key=score_of, reverse=True)
    notified_keys: List[str] = []

    try:
        with httpx.Client(timeout=10.0) as client:
            if top_hits:
                lines = []
                for j in top_hits[:5]:
                    sc = score_of(j)
                    ev = eval_map.get(j.job_key)
                    raw_tier = (ev.tier if ev else j.tier) or ""
                    tier = " ".join(raw_tier.split()[:2]) or "N/A"
                    lines.append(f"[{sc}] {j.company} - {j.title} ({tier}, {j.freshness_tag})\n{j.url}")
                if len(top_hits) > 5:
                    lines.append(f"... +{len(top_hits) - 5} ilan daha (rapor & Google Sheets)")

                title = f"job-scout: {len(top_hits)} yeni yuksek puanli ilan"
                body = "\n\n".join(lines)
                resp = client.post(
                    settings.ntfy_url,
                    content=body.encode("utf-8"),
                    headers={
                        "Title": title,
                        "Priority": "high" if any(score_of(j) >= 85 for j in top_hits) else "default",
                        "Tags": "briefcase,dart",
                        "Click": top_hits[0].url,
                    },
                )
                if 200 <= resp.status_code < 400:
                    notified_keys = [j.job_key for j in top_hits]
                    logger.info("ntfy sent (%s): %d top hits", resp.status_code, len(top_hits))
                else:
                    logger.warning("ntfy returned non-2xx status (%s); hits not marked notified", resp.status_code)
            else:
                title = "job-scout: tarama tamamlandi"
                body = (
                    f"Taranan: {stats.get('total_fetched', 0)} | Filtreyi gecen: {stats.get('kept', 0)} | "
                    f"Yeni: {len(jobs)} | >={settings.min_notify_score} puan: 0"
                )
                resp = client.post(
                    settings.ntfy_url,
                    content=body.encode("utf-8"),
                    headers={"Title": title, "Priority": "low", "Tags": "mag"},
                )
                logger.info("ntfy quiet summary sent (%s)", resp.status_code)
    except Exception as exc:
        logger.error("ntfy notification failed: %s", exc)
        return []

    return notified_keys


def send_email_digest(md_path: Path, settings: Settings, hit_count: int) -> None:
    if not (settings.smtp_user and settings.smtp_app_password and settings.digest_to_email):
        return
    if hit_count == 0:
        return
    msg = EmailMessage()
    msg["Subject"] = f"[job-scout] {datetime.now().strftime('%Y-%m-%d')} — {hit_count} yeni ilan özeti"
    msg["From"] = settings.smtp_user
    msg["To"] = settings.digest_to_email
    msg.set_content(md_path.read_text(encoding="utf-8"))
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as server:
            server.starttls()
            server.login(settings.smtp_user, settings.smtp_app_password)
            server.send_message(msg)
        logger.info("Email digest sent to %s", settings.digest_to_email)
    except Exception as exc:
        logger.error("Email digest failed: %s", exc)


def push_to_google_sheets(
    jobs: List[JobPosting],
    eval_map: Dict[str, JobEvaluation],
    settings: Settings,
) -> int:
    """Append new ranked jobs to Google Sheets via Apps Script Web App webhook."""
    if not settings.sheets_webhook_url or not jobs:
        return 0

    today = datetime.now().strftime("%Y-%m-%d")
    rows = []
    skipped_low = 0
    for j in jobs:
        ev = eval_map.get(j.job_key)
        score = ev.score if ev else j.pre_score
        tier = ev.tier if ev else j.tier
        if score < settings.min_sheets_score or tier.strip().lower() == "red":
            skipped_low += 1
            continue
        rows.append([
            today,
            score,
            sanitize_spreadsheet_cell(j.company),
            sanitize_spreadsheet_cell(j.title),
            sanitize_spreadsheet_cell(j.url),
            "Yeni",
            sanitize_spreadsheet_cell(tier),
            sanitize_spreadsheet_cell(j.location or "Remote"),
            sanitize_spreadsheet_cell(j.freshness_tag),
            sanitize_spreadsheet_cell(
                ev.visa_or_relocation_signal if ev else ("Evet" if j.visa_sponsorship else "")
            ),
            sanitize_spreadsheet_cell(ev.match_reason if ev else ""),
            sanitize_spreadsheet_cell(ev.gap_or_risk if ev else ""),
            sanitize_spreadsheet_cell(", ".join(ev.highlight_projects) if ev else ""),
            sanitize_spreadsheet_cell(ev.followup_draft if ev else ""),
            sanitize_spreadsheet_cell(j.source),
            "gemini" if ev else "heuristic",
            sanitize_spreadsheet_cell(j.job_key),
        ])

    if skipped_low:
        logger.info("Skipped %d low-score/Red jobs from Google Sheets push (kept in SQLite)", skipped_low)
    if not rows:
        return 0

    payload = {"token": settings.sheets_webhook_token, "rows": rows}
    try:
        with httpx.Client(timeout=20.0, follow_redirects=True) as client:
            resp = client.post(settings.sheets_webhook_url, json=payload)
            logger.info("Sheets webhook response (%s): %s", resp.status_code, resp.text[:200])
            if resp.status_code == 200:
                try:
                    data = resp.json()
                    if data.get("ok") is True:
                        return len(rows)
                    logger.error("Sheets webhook rejected payload: %s", data)
                except ValueError:
                    logger.error("Sheets webhook returned non-JSON response: %s", resp.text[:200])
    except Exception as exc:
        logger.error("Sheets webhook push failed: %s", exc)
    return 0


def ping_uptime_kuma(settings: Settings, msg: str = "OK") -> None:
    if not settings.uptime_kuma_push_url:
        return
    try:
        parts = urlsplit(settings.uptime_kuma_push_url)
        params = dict(parse_qsl(parts.query, keep_blank_values=True))
        params["status"] = params.get("status") or "up"
        params["msg"] = msg
        url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), parts.fragment))
        resp = httpx.get(url, timeout=8.0)
        logger.info("Uptime Kuma heartbeat sent (%s)", resp.status_code)
    except Exception as exc:
        logger.warning("Uptime Kuma heartbeat failed: %s", exc)
