from __future__ import annotations

import html
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from .models import JobPosting

logger = logging.getLogger(__name__)
USER_AGENT = "job-scout/0.1 (+https://github.com/karsterr)"
TAG_RE = re.compile(r"<[^>]+>")


def strip_html(raw: str | None, max_len: int = 3500) -> str:
    if not raw:
        return ""
    text = html.unescape(TAG_RE.sub(" ", raw))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:max_len]


def parse_dt(value: Any) -> Optional[datetime]:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:  # milliseconds
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except Exception:
            return None
    if isinstance(value, str):
        s = value.strip()
        if s.isdigit():
            return parse_dt(int(s))
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except Exception:
            return None
    return None


def fetch_greenhouse(client: httpx.Client, company: Dict[str, str]) -> List[JobPosting]:
    slug = company["slug"]
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
    resp = client.get(url)
    if resp.status_code != 200:
        logger.warning("Greenhouse %s returned %s", slug, resp.status_code)
        return []
    jobs = []
    for item in resp.json().get("jobs", []):
        loc = (item.get("location") or {}).get("name", "") or ""
        desc = strip_html(item.get("content", ""))
        pub = parse_dt(item.get("updated_at") or item.get("first_published"))
        jobs.append(
            JobPosting(
                source="greenhouse",
                external_id=str(item.get("id", "")),
                company=company["name"],
                title=(item.get("title") or "").strip(),
                location=loc.strip(),
                url=item.get("absolute_url") or "",
                description=desc,
                published_at=pub,
                is_remote="remote" in (loc + " " + (item.get("title") or "")).lower(),
                tags=[company.get("region", "")],
            )
        )
    return jobs


def fetch_lever(client: httpx.Client, company: Dict[str, str]) -> List[JobPosting]:
    slug = company["slug"]
    url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
    resp = client.get(url)
    if resp.status_code != 200:
        logger.warning("Lever %s returned %s", slug, resp.status_code)
        return []
    jobs = []
    for item in resp.json():
        cats = item.get("categories") or {}
        loc = cats.get("location") or ""
        workplace = (item.get("workplaceType") or "").lower()
        desc_parts = [item.get("descriptionPlain") or strip_html(item.get("description", ""))]
        for lst in item.get("lists") or []:
            desc_parts.append(f"{lst.get('text', '')}: {strip_html(lst.get('content', ''), 800)}")
        jobs.append(
            JobPosting(
                source="lever",
                external_id=str(item.get("id", "")),
                company=company["name"],
                title=(item.get("text") or "").strip(),
                location=loc.strip(),
                url=item.get("hostedUrl") or item.get("applyUrl") or "",
                description=" ".join(desc_parts)[:3500],
                published_at=parse_dt(item.get("createdAt")),
                is_remote=("remote" in workplace or "remote" in loc.lower()),
                tags=[company.get("region", ""), workplace],
            )
        )
    return jobs


def fetch_ashby(client: httpx.Client, company: Dict[str, str]) -> List[JobPosting]:
    slug = company["slug"]
    url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
    resp = client.get(url)
    if resp.status_code != 200:
        logger.warning("Ashby %s returned %s", slug, resp.status_code)
        return []
    jobs = []
    for item in resp.json().get("jobs", []):
        loc = item.get("location") or ""
        is_remote = bool(item.get("isRemote")) or ("remote" in loc.lower())
        desc = strip_html(item.get("descriptionPlain") or item.get("descriptionHtml", ""))
        jobs.append(
            JobPosting(
                source="ashby",
                external_id=str(item.get("id", "")),
                company=company["name"],
                title=(item.get("title") or "").strip(),
                location=loc.strip(),
                url=item.get("jobUrl") or item.get("applyUrl") or "",
                description=desc,
                published_at=parse_dt(item.get("publishedAt")),
                is_remote=is_remote,
                tags=[company.get("region", ""), item.get("workplaceType") or ""],
            )
        )
    return jobs


def fetch_workable(client: httpx.Client, company: Dict[str, str]) -> List[JobPosting]:
    slug = company["slug"]
    url = f"https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true"
    resp = client.get(url)
    if resp.status_code != 200:
        logger.warning("Workable %s returned %s", slug, resp.status_code)
        return []
    jobs = []
    for item in resp.json().get("jobs", []):
        loc_parts = [item.get("city") or "", item.get("state") or "", item.get("country") or ""]
        loc = ", ".join(p for p in loc_parts if p)
        if item.get("telecommuting"):
            loc = f"Remote ({loc})" if loc else "Remote"
        desc = strip_html(item.get("description", ""))
        jobs.append(
            JobPosting(
                source="workable",
                external_id=str(item.get("shortcode") or item.get("id") or ""),
                company=company["name"],
                title=(item.get("title") or "").strip(),
                location=loc.strip(),
                url=item.get("url") or item.get("shortlink") or "",
                description=desc,
                published_at=parse_dt(item.get("published_on")),
                is_remote=bool(item.get("telecommuting")) or ("remote" in loc.lower()),
                tags=[company.get("region", "")],
            )
        )
    return jobs


def fetch_arbeitnow(client: httpx.Client) -> List[JobPosting]:
    """Europe/Germany focused free JSON API with explicit remote & visa tags."""
    url = "https://www.arbeitnow.com/api/job-board-api"
    resp = client.get(url)
    if resp.status_code != 200:
        logger.warning("Arbeitnow returned %s", resp.status_code)
        return []
    jobs = []
    for item in resp.json().get("data", []):
        tags = [str(t) for t in (item.get("tags") or [])]
        desc = strip_html(item.get("description", ""))
        visa = "visa" in " ".join(tags).lower() or "visa sponsorship" in desc.lower()
        jobs.append(
            JobPosting(
                source="arbeitnow",
                external_id=str(item.get("slug") or ""),
                company=(item.get("company_name") or "").strip(),
                title=(item.get("title") or "").strip(),
                location=(item.get("location") or "").strip(),
                url=item.get("url") or "",
                description=desc,
                published_at=parse_dt(item.get("created_at")),
                is_remote=bool(item.get("remote")),
                visa_sponsorship=visa,
                tags=tags,
            )
        )
    return jobs


def fetch_remotive(client: httpx.Client) -> List[JobPosting]:
    jobs = []
    for cat in ("software-dev", "data"):
        url = f"https://remotive.com/api/remote-jobs?category={cat}&limit=60"
        resp = client.get(url)
        if resp.status_code != 200:
            logger.warning("Remotive %s returned %s", cat, resp.status_code)
            continue
        for item in resp.json().get("jobs", []):
            jobs.append(
                JobPosting(
                    source="remotive",
                    external_id=str(item.get("id", "")),
                    company=(item.get("company_name") or "").strip(),
                    title=(item.get("title") or "").strip(),
                    location=(item.get("candidate_required_location") or "Worldwide").strip(),
                    url=item.get("url") or "",
                    description=strip_html(item.get("description", "")),
                    published_at=parse_dt(item.get("publication_date")),
                    is_remote=True,
                    tags=[cat] + [str(t) for t in (item.get("tags") or [])[:5]],
                )
            )
    return jobs


def fetch_remoteok(client: httpx.Client) -> List[JobPosting]:
    url = "https://remoteok.com/api"
    resp = client.get(url)
    if resp.status_code != 200:
        logger.warning("RemoteOK returned %s", resp.status_code)
        return []
    data = resp.json()
    jobs = []
    for item in data[1:80] if isinstance(data, list) else []:
        if not isinstance(item, dict) or not item.get("position"):
            continue
        jobs.append(
            JobPosting(
                source="remoteok",
                external_id=str(item.get("id") or item.get("slug") or ""),
                company=(item.get("company") or "").strip(),
                title=(item.get("position") or "").strip(),
                location=(item.get("location") or "Worldwide").strip(),
                url=item.get("url") or item.get("apply_url") or "",
                description=strip_html(item.get("description", "")),
                published_at=parse_dt(item.get("date") or item.get("epoch")),
                is_remote=True,
                tags=[str(t) for t in (item.get("tags") or [])[:6]],
            )
        )
    return jobs


def collect_all(companies_path: Path) -> List[JobPosting]:
    cfg = json.loads(companies_path.read_text(encoding="utf-8"))
    all_jobs: List[JobPosting] = []
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=15.0, follow_redirects=True) as client:
        for provider, fetcher in (
            ("greenhouse", fetch_greenhouse),
            ("lever", fetch_lever),
            ("ashby", fetch_ashby),
            ("workable", fetch_workable),
        ):
            for company in cfg.get(provider, []):
                try:
                    found = fetcher(client, company)
                    logger.info("%s/%s -> %d jobs", provider, company["slug"], len(found))
                    all_jobs.extend(found)
                except Exception as exc:
                    logger.warning("Error fetching %s/%s: %s", provider, company["slug"], exc)

        feeds = cfg.get("feeds", {})
        for name, fn in (("arbeitnow", fetch_arbeitnow), ("remotive", fetch_remotive), ("remoteok", fetch_remoteok)):
            if feeds.get(name):
                try:
                    found = fn(client)
                    logger.info("feed/%s -> %d jobs", name, len(found))
                    all_jobs.extend(found)
                except Exception as exc:
                    logger.warning("Error fetching feed/%s: %s", name, exc)

    return all_jobs
