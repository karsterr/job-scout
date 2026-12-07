from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

import httpx

from .models import JobPosting

logger = logging.getLogger(__name__)
USER_AGENT = "job-scout/0.2 (+https://github.com/karsterr)"
TAG_RE = re.compile(r"<[^>]+>")
DEFAULT_MAX_CONCURRENCY = 8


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
        if not s:
            return None
        if s.isdigit():
            return parse_dt(int(s))
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except Exception:
            pass
        try:
            dt = parsedate_to_datetime(s)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except Exception:
            return None
    return None


def _short_id(raw: str) -> str:
    cleaned = raw.strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 48 and "://" not in cleaned:
        return cleaned
    return hashlib.sha1(cleaned.encode("utf-8")).hexdigest()[:16]


def parse_rss_xml(xml_text: str, feed_cfg: Dict[str, Any]) -> List[JobPosting]:
    """Parse standard RSS 2.0 or Atom XML into JobPosting objects."""
    if not xml_text or not xml_text.strip():
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        logger.warning("RSS XML parse failed for %s: %s", feed_cfg.get("slug", "rss"), exc)
        return []

    source_slug = str(feed_cfg.get("slug") or "rss").strip()
    default_company = str(feed_cfg.get("name") or source_slug).strip()
    default_loc = str(feed_cfg.get("default_location") or "").strip()
    default_remote = bool(feed_cfg.get("is_remote", False))
    split_title_company = bool(feed_cfg.get("split_title_company", False))
    region_tag = str(feed_cfg.get("region") or "").strip()

    jobs: List[JobPosting] = []

    # RSS 2.0 <item>
    items = root.findall(".//item")
    for item in items:
        raw_title = (item.findtext("title") or "").strip()
        if not raw_title:
            continue
        company = default_company
        title = raw_title
        if split_title_company and ":" in raw_title:
            left, right = raw_title.split(":", 1)
            if left.strip() and right.strip():
                company = left.strip()
                title = right.strip()

        link = (item.findtext("link") or "").strip()
        guid = (item.findtext("guid") or link or raw_title).strip()
        desc = strip_html(item.findtext("description") or "")
        pub = parse_dt(item.findtext("pubDate"))
        item_region = (item.findtext("region") or "").strip()
        location = item_region or default_loc
        category = (item.findtext("category") or "").strip()
        tags = [t for t in (region_tag, category) if t]

        jobs.append(
            JobPosting(
                source=f"rss:{source_slug}",
                external_id=_short_id(guid),
                company=company,
                title=title,
                location=location,
                url=link,
                description=desc,
                published_at=pub,
                is_remote=default_remote or ("remote" in f"{title} {location}".lower()),
                tags=tags,
            )
        )

    if jobs:
        return jobs

    # Atom <entry>
    atom_ns = "{http://www.w3.org/2005/Atom}"
    entries = root.findall(f".//{atom_ns}entry") or root.findall(".//entry")
    for entry in entries:
        raw_title = (entry.findtext(f"{atom_ns}title") or entry.findtext("title") or "").strip()
        if not raw_title:
            continue
        link_el = entry.find(f"{atom_ns}link")
        if link_el is None:
            link_el = entry.find("link")
        link = ""
        if link_el is not None:
            link = (link_el.attrib.get("href") or link_el.text or "").strip()
        entry_id = (entry.findtext(f"{atom_ns}id") or entry.findtext("id") or link or raw_title).strip()
        summary = (
            entry.findtext(f"{atom_ns}summary")
            or entry.findtext("summary")
            or entry.findtext(f"{atom_ns}content")
            or entry.findtext("content")
            or ""
        )
        pub_raw = (
            entry.findtext(f"{atom_ns}updated")
            or entry.findtext("updated")
            or entry.findtext(f"{atom_ns}published")
            or entry.findtext("published")
        )
        jobs.append(
            JobPosting(
                source=f"rss:{source_slug}",
                external_id=_short_id(entry_id),
                company=default_company,
                title=raw_title,
                location=default_loc,
                url=link,
                description=strip_html(summary),
                published_at=parse_dt(pub_raw),
                is_remote=default_remote or ("remote" in f"{raw_title} {default_loc}".lower()),
                tags=[region_tag] if region_tag else [],
            )
        )

    return jobs


async def fetch_greenhouse(client: httpx.AsyncClient, company: Dict[str, str]) -> List[JobPosting]:
    slug = company["slug"]
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
    resp = await client.get(url)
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


async def fetch_lever(client: httpx.AsyncClient, company: Dict[str, str]) -> List[JobPosting]:
    slug = company["slug"]
    url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
    resp = await client.get(url)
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


async def fetch_ashby(client: httpx.AsyncClient, company: Dict[str, str]) -> List[JobPosting]:
    slug = company["slug"]
    url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
    resp = await client.get(url)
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


async def fetch_workable(client: httpx.AsyncClient, company: Dict[str, str]) -> List[JobPosting]:
    slug = company["slug"]
    url = f"https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true"
    resp = await client.get(url)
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


async def fetch_arbeitnow(client: httpx.AsyncClient) -> List[JobPosting]:
    """Europe/Germany focused free JSON API with explicit remote & visa tags."""
    url = "https://www.arbeitnow.com/api/job-board-api"
    resp = await client.get(url)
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


async def fetch_remotive(client: httpx.AsyncClient) -> List[JobPosting]:
    jobs = []
    for cat in ("software-dev", "data", "devops", "qa"):
        url = f"https://remotive.com/api/remote-jobs?category={cat}&limit=60"
        resp = await client.get(url)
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


async def fetch_remoteok(client: httpx.AsyncClient) -> List[JobPosting]:
    url = "https://remoteok.com/api"
    resp = await client.get(url)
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


async def fetch_jobicy(client: httpx.AsyncClient) -> List[JobPosting]:
    """Public remote jobs JSON API."""
    url = "https://jobicy.com/api/v2/remote-jobs?count=50"
    resp = await client.get(url)
    if resp.status_code != 200:
        logger.warning("Jobicy returned %s", resp.status_code)
        return []
    jobs = []
    for item in resp.json().get("jobs", []):
        geo = (item.get("jobGeo") or "Worldwide").strip()
        industries = [str(x) for x in (item.get("jobIndustry") or [])[:3]]
        level = str(item.get("jobLevel") or "").strip()
        tags = [t for t in (["global-remote", level] + industries) if t]
        jobs.append(
            JobPosting(
                source="jobicy",
                external_id=str(item.get("id") or item.get("jobSlug") or ""),
                company=(item.get("companyName") or "").strip(),
                title=(item.get("jobTitle") or "").strip(),
                location=geo,
                url=item.get("url") or "",
                description=strip_html(item.get("jobDescription") or item.get("jobExcerpt") or ""),
                published_at=parse_dt(item.get("pubDate")),
                is_remote=True,
                tags=tags,
            )
        )
    return jobs


async def fetch_himalayas(client: httpx.AsyncClient) -> List[JobPosting]:
    """Public remote jobs JSON API with explicit locationRestrictions."""
    url = "https://himalayas.app/jobs/api?limit=50"
    resp = await client.get(url)
    if resp.status_code != 200:
        logger.warning("Himalayas returned %s", resp.status_code)
        return []
    jobs = []
    for item in resp.json().get("jobs", []):
        restrictions = item.get("locationRestrictions") or []
        location = ", ".join(str(r) for r in restrictions if r) if restrictions else "Worldwide"
        categories = [str(c) for c in (item.get("categories") or [])[:4]]
        seniority = [str(s) for s in (item.get("seniority") or [])[:2]]
        guid = str(item.get("guid") or item.get("applicationLink") or "")
        jobs.append(
            JobPosting(
                source="himalayas",
                external_id=_short_id(guid),
                company=(item.get("companyName") or "").strip(),
                title=(item.get("title") or "").strip(),
                location=location,
                url=item.get("applicationLink") or guid,
                description=strip_html(item.get("description") or item.get("excerpt") or ""),
                published_at=parse_dt(item.get("pubDate")),
                is_remote=True,
                tags=["global-remote"] + seniority + categories,
            )
        )
    return jobs


async def fetch_rss_feed(client: httpx.AsyncClient, feed_cfg: Dict[str, Any]) -> List[JobPosting]:
    url = str(feed_cfg.get("url") or "").strip()
    slug = str(feed_cfg.get("slug") or "rss").strip()
    if not url:
        return []
    resp = await client.get(url)
    if resp.status_code != 200:
        logger.warning("RSS feed %s returned %s", slug, resp.status_code)
        return []
    return parse_rss_xml(resp.text, feed_cfg)


async def collect_all_async(
    companies_path: Path,
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
) -> List[JobPosting]:
    cfg = json.loads(companies_path.read_text(encoding="utf-8"))
    sem = asyncio.Semaphore(max_concurrency)

    async def _bounded(label: str, coro_factory: Callable[[], Awaitable[List[JobPosting]]]) -> List[JobPosting]:
        async with sem:
            try:
                found = await coro_factory()
                logger.info("%s -> %d jobs", label, len(found))
                return found
            except Exception as exc:
                logger.warning("Error fetching %s: %s", label, exc)
                return []

    limits = httpx.Limits(
        max_connections=max_concurrency * 2,
        max_keepalive_connections=max_concurrency,
    )
    async with httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT},
        timeout=15.0,
        follow_redirects=True,
        limits=limits,
    ) as client:
        tasks: List[Awaitable[List[JobPosting]]] = []

        for provider, fetcher in (
            ("greenhouse", fetch_greenhouse),
            ("lever", fetch_lever),
            ("ashby", fetch_ashby),
            ("workable", fetch_workable),
        ):
            for company in cfg.get(provider, []):
                label = f"{provider}/{company['slug']}"
                tasks.append(_bounded(label, lambda fn=fetcher, c=company: fn(client, c)))

        feeds = cfg.get("feeds", {})
        for name, fn in (
            ("arbeitnow", fetch_arbeitnow),
            ("remotive", fetch_remotive),
            ("remoteok", fetch_remoteok),
            ("jobicy", fetch_jobicy),
            ("himalayas", fetch_himalayas),
        ):
            if feeds.get(name):
                tasks.append(_bounded(f"feed/{name}", lambda f=fn: f(client)))

        for rss_cfg in cfg.get("rss_feeds", []):
            if rss_cfg.get("enabled", True):
                slug = rss_cfg.get("slug") or rss_cfg.get("name") or "rss"
                tasks.append(_bounded(f"rss/{slug}", lambda rc=rss_cfg: fetch_rss_feed(client, rc)))

        results = await asyncio.gather(*tasks)

    all_jobs: List[JobPosting] = []
    for batch in results:
        all_jobs.extend(batch)
    return all_jobs


def collect_all(companies_path: Path, max_concurrency: int = DEFAULT_MAX_CONCURRENCY) -> List[JobPosting]:
    """Synchronous CLI wrapper over concurrent async collection."""
    return asyncio.run(collect_all_async(companies_path, max_concurrency=max_concurrency))
