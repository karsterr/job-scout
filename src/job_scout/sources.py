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
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

import httpx

from .config import DEFAULT_JOOBLE_QUERIES
from .models import JobPosting

logger = logging.getLogger(__name__)
USER_AGENT = "job-scout/0.4 (+https://github.com/karsterr)"
TAG_RE = re.compile(r"<[^>]+>")
DEFAULT_MAX_CONCURRENCY = 8
TEAMTAILOR_LOC_NS = "{https://teamtailor.com/locations}"
DOT_DATE_RE = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})$")
HN_LOC_HINT_RE = re.compile(
    r"\b(remote|onsite|on-site|hybrid|worldwide|anywhere|emea|europe|eu|turkey|türkiye|turkiye|"
    r"berlin|munich|london|amsterdam|paris|dublin|zurich|stockholm|warsaw|prague|vienna|madrid|barcelona|"
    r"germany|uk|united kingdom|netherlands|switzerland|france|spain|poland|ireland|sweden|norway|finland|"
    r"san francisco|sf|nyc|new york|seattle|austin|boston|usa|us|canada)\b",
    re.IGNORECASE,
)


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
        m_dot = DOT_DATE_RE.match(s)
        if m_dot:
            try:
                day, month, year = int(m_dot.group(1)), int(m_dot.group(2)), int(m_dot.group(3))
                return datetime(year, month, day, tzinfo=timezone.utc)
            except ValueError:
                return None
        iso_candidate = s
        if iso_candidate.upper().endswith(" UTC"):
            iso_candidate = iso_candidate[:-4].strip() + "+00:00"
        elif iso_candidate.endswith("Z"):
            iso_candidate = iso_candidate[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(iso_candidate)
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
    title_company_sep = str(feed_cfg.get("title_company_separator") or (":" if split_title_company else ""))
    company_after_sep = bool(feed_cfg.get("company_after_separator", False))
    extract_prefix_location = bool(feed_cfg.get("extract_prefix_location", False))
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
        if title_company_sep and title_company_sep in raw_title:
            if company_after_sep:
                left, right = raw_title.rsplit(title_company_sep, 1)
                if left.strip() and right.strip():
                    title = left.strip()
                    company = right.strip()
            else:
                left, right = raw_title.split(title_company_sep, 1)
                if left.strip() and right.strip():
                    company = left.strip()
                    title = right.strip()

        link = (item.findtext("link") or "").strip()
        guid = (item.findtext("guid") or link or raw_title).strip()
        raw_desc = item.findtext("description") or ""
        prefix_loc = ""
        if extract_prefix_location and raw_desc:
            idx = raw_desc.find("<")
            if idx > 0:
                candidate = html.unescape(raw_desc[:idx]).strip()
                if 2 <= len(candidate) <= 100:
                    prefix_loc = candidate
        desc = strip_html(raw_desc)
        pub = parse_dt(item.findtext("pubDate"))
        item_region = (item.findtext("region") or "").strip()
        location = item_region or prefix_loc or default_loc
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


def parse_smartrecruiters_postings(data: Dict[str, Any], company: Dict[str, Any]) -> List[JobPosting]:
    """Parse SmartRecruiters public postings JSON payload into JobPosting objects."""
    slug = str(company["slug"])
    company_name = str(company["name"])
    region = str(company.get("region") or "").strip()
    jobs: List[JobPosting] = []
    for item in data.get("content", []) or []:
        if not isinstance(item, dict):
            continue
        title = (item.get("name") or "").strip()
        if not title:
            continue
        ext_id = str(item.get("id") or item.get("uuid") or "")
        if not ext_id:
            continue

        loc_obj = item.get("location") or {}
        full_loc = re.sub(r",\s*,+", ",", (loc_obj.get("fullLocation") or "").strip()).strip(" ,")
        if not full_loc:
            loc_parts = [
                str(loc_obj.get("city") or "").strip(),
                str(loc_obj.get("region") or "").strip(),
                str(loc_obj.get("country") or "").strip().upper(),
            ]
            full_loc = ", ".join(p for p in loc_parts if p)

        is_remote = bool(loc_obj.get("remote")) or ("remote" in f"{title} {full_loc}".lower())
        if is_remote and full_loc and "remote" not in full_loc.lower():
            full_loc = f"Remote ({full_loc})"
        elif is_remote and not full_loc:
            full_loc = "Remote"

        company_obj = item.get("company") or {}
        identifier = str(company_obj.get("identifier") or slug)
        posting_url = str(item.get("postingUrl") or "").strip()
        if not posting_url:
            posting_url = f"https://jobs.smartrecruiters.com/{identifier}/{ext_id}"

        dept = str((item.get("department") or {}).get("label") or "").strip()
        func = str((item.get("function") or {}).get("label") or "").strip()
        exp = str((item.get("experienceLevel") or {}).get("label") or "").strip()
        emp = str((item.get("typeOfEmployment") or {}).get("label") or "").strip()
        industry = str((item.get("industry") or {}).get("label") or "").strip()
        work_mode = "Remote" if is_remote else ("Hybrid" if loc_obj.get("hybrid") else "")

        job_ad_text = ""
        job_ad = item.get("jobAd")
        if isinstance(job_ad, dict):
            sections = job_ad.get("sections") or {}
            if isinstance(sections, dict):
                parts = [
                    strip_html((sec or {}).get("text", ""), 1200)
                    for sec in sections.values()
                    if isinstance(sec, dict) and sec.get("text")
                ]
                job_ad_text = " ".join(p for p in parts if p)

        meta_summary = " | ".join(p for p in (dept, func, exp, emp, industry, work_mode) if p)
        desc = (f"{meta_summary} {job_ad_text}".strip() if job_ad_text else meta_summary)[:3500]
        tags = [t for t in (region, dept, exp, work_mode.lower()) if t]

        jobs.append(
            JobPosting(
                source="smartrecruiters",
                external_id=ext_id,
                company=company_name,
                title=title,
                location=full_loc,
                url=posting_url,
                description=desc,
                published_at=parse_dt(item.get("releasedDate")),
                is_remote=is_remote,
                tags=tags,
            )
        )
    return jobs


async def fetch_smartrecruiters(client: httpx.AsyncClient, company: Dict[str, Any]) -> List[JobPosting]:
    """Fetch public postings from SmartRecruiters JSON API.

    Supports optional `country` (single country-filtered query) or `countries`
    (list of extra country codes such as ["tr"] queried in addition to the latest
    global/default postings, deduplicated by external_id).
    """
    slug = str(company["slug"])
    limit = int(company.get("limit", 100))
    base_url = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings"

    query_params_list: List[Dict[str, Any]] = []
    single_country = str(company.get("country") or "").strip().lower()
    extra_countries = [str(c).strip().lower() for c in (company.get("countries") or []) if str(c).strip()]

    if single_country:
        query_params_list.append({"limit": limit, "country": single_country})
    else:
        query_params_list.append({"limit": limit})
        for cc in extra_countries:
            query_params_list.append({"limit": limit, "country": cc})

    jobs: List[JobPosting] = []
    seen_ids: set[str] = set()
    for params in query_params_list:
        resp = await client.get(base_url, params=params)
        if resp.status_code != 200:
            logger.warning("SmartRecruiters %s (%s) returned %s", slug, params.get("country", "all"), resp.status_code)
            continue
        for job in parse_smartrecruiters_postings(resp.json(), company):
            if job.external_id not in seen_ids:
                seen_ids.add(job.external_id)
                jobs.append(job)
    return jobs


def parse_teamtailor_rss(xml_text: str, company: Dict[str, Any]) -> List[JobPosting]:
    """Parse Teamtailor public jobs.rss XML feed into JobPosting objects."""
    if not xml_text or not xml_text.strip():
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        logger.warning("Teamtailor XML parse failed for %s: %s", company.get("slug", "teamtailor"), exc)
        return []

    company_name = str(company["name"])
    region = str(company.get("region") or "").strip()
    default_loc = str(company.get("default_location") or "").strip()
    jobs: List[JobPosting] = []

    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        if not title:
            continue
        link = (item.findtext("link") or "").strip()
        guid = (item.findtext("guid") or link or title).strip()
        desc = strip_html(item.findtext("description") or "")
        pub = parse_dt(item.findtext("pubDate"))
        remote_status = (item.findtext("remoteStatus") or "").strip().lower()
        dept = (item.findtext(f"{TEAMTAILOR_LOC_NS}department") or "").strip()
        role = (item.findtext(f"{TEAMTAILOR_LOC_NS}role") or "").strip()

        loc_strings: List[str] = []
        locs_el = item.find(f"{TEAMTAILOR_LOC_NS}locations")
        if locs_el is not None:
            for loc_el in locs_el.findall(f"{TEAMTAILOR_LOC_NS}location"):
                city = (loc_el.findtext(f"{TEAMTAILOR_LOC_NS}city") or "").strip()
                country = (loc_el.findtext(f"{TEAMTAILOR_LOC_NS}country") or "").strip()
                loc_name = (loc_el.findtext(f"{TEAMTAILOR_LOC_NS}name") or "").strip()
                if city and country:
                    entry = f"{city}, {country}"
                else:
                    entry = loc_name or city or country
                if entry and entry not in loc_strings:
                    loc_strings.append(entry)

        location = " / ".join(loc_strings[:3]) if loc_strings else default_loc
        is_remote = remote_status in {"fully", "remote", "true"} or ("remote" in f"{title} {location}".lower())
        if is_remote and location and "remote" not in location.lower():
            location = f"Remote ({location})"
        elif is_remote and not location:
            location = "Remote"

        tags = [t for t in (region, dept, role, remote_status) if t and t != "none"]
        jobs.append(
            JobPosting(
                source="teamtailor",
                external_id=_short_id(guid),
                company=company_name,
                title=title,
                location=location.strip(),
                url=link,
                description=desc,
                published_at=pub,
                is_remote=is_remote,
                tags=tags,
            )
        )
    return jobs


async def fetch_teamtailor(client: httpx.AsyncClient, company: Dict[str, Any]) -> List[JobPosting]:
    slug = str(company["slug"])
    url = f"https://{slug}.teamtailor.com/jobs.rss"
    resp = await client.get(url)
    if resp.status_code != 200:
        logger.warning("Teamtailor %s returned %s", slug, resp.status_code)
        return []
    return parse_teamtailor_rss(resp.text, company)


def parse_recruitee_offers(data: Dict[str, Any], company: Dict[str, Any]) -> List[JobPosting]:
    """Parse Recruitee public /api/offers/ JSON payload into JobPosting objects."""
    company_name = str(company["name"])
    region = str(company.get("region") or "").strip()
    jobs: List[JobPosting] = []

    for item in data.get("offers", []) or []:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "published").strip().lower()
        if status and status != "published":
            continue
        title = (item.get("title") or "").strip()
        if not title:
            continue
        ext_id = str(item.get("id") or item.get("slug") or "")
        if not ext_id:
            continue

        city = str(item.get("city") or "").strip()
        country = str(item.get("country") or "").strip()
        city_country = ", ".join(p for p in (city, country) if p)
        raw_loc = str(item.get("location") or "").strip()
        is_remote = bool(item.get("remote")) or ("remote" in f"{raw_loc} {title}".lower())

        if city_country and city_country.lower() not in raw_loc.lower():
            if is_remote:
                loc = f"Remote ({city_country})"
            else:
                loc = city_country
        else:
            loc = raw_loc or city_country
            if is_remote and loc and "remote" not in loc.lower():
                loc = f"Remote ({loc})"
            elif is_remote and not loc:
                loc = "Remote"

        desc_parts = [
            strip_html(item.get("description") or "", 2200),
            strip_html(item.get("requirements") or "", 1300),
        ]
        desc = " ".join(p for p in desc_parts if p)[:3500]
        dept = str(item.get("department") or "").strip()
        exp = str(item.get("experience_code") or "").strip()
        item_tags = [str(t) for t in (item.get("tags") or [])[:4] if t]
        tags = [t for t in ([region, dept, exp] + item_tags) if t]

        jobs.append(
            JobPosting(
                source="recruitee",
                external_id=ext_id,
                company=company_name,
                title=title,
                location=loc.strip(),
                url=str(item.get("careers_url") or item.get("careers_apply_url") or "").strip(),
                description=desc,
                published_at=parse_dt(item.get("published_at") or item.get("created_at")),
                is_remote=is_remote,
                tags=tags,
            )
        )
    return jobs


async def fetch_recruitee(client: httpx.AsyncClient, company: Dict[str, Any]) -> List[JobPosting]:
    slug = str(company["slug"])
    url = f"https://{slug}.recruitee.com/api/offers/"
    resp = await client.get(url)
    if resp.status_code != 200:
        logger.warning("Recruitee %s returned %s", slug, resp.status_code)
        return []
    return parse_recruitee_offers(resp.json(), company)


def parse_personio_xml(xml_text: str, company: Dict[str, Any]) -> List[JobPosting]:
    """Parse Personio public XML career feed into JobPosting objects."""
    if not xml_text or not xml_text.strip():
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        logger.warning("Personio XML parse failed for %s: %s", company.get("slug", "personio"), exc)
        return []

    slug = str(company["slug"])
    tld = str(company.get("tld") or "de").strip().lstrip(".")
    company_name = str(company["name"])
    region = str(company.get("region") or "").strip()
    jobs: List[JobPosting] = []

    for pos in root.findall(".//position"):
        title = (pos.findtext("name") or "").strip()
        if not title:
            continue
        ext_id = (pos.findtext("id") or "").strip()
        if not ext_id:
            continue

        offices: List[str] = []
        primary_office = (pos.findtext("office") or "").strip()
        if primary_office:
            offices.append(primary_office)
        add_offices = pos.find("additionalOffices")
        if add_offices is not None:
            for off_el in add_offices.findall("office"):
                txt = (off_el.text or "").strip()
                if txt and txt not in offices:
                    offices.append(txt)
        location = " / ".join(offices[:3])

        desc_parts: List[str] = []
        jds = pos.find("jobDescriptions")
        if jds is not None:
            for jd in jds.findall("jobDescription"):
                heading = (jd.findtext("name") or "").strip()
                val = strip_html(jd.findtext("value") or "", 1400)
                if heading and val:
                    desc_parts.append(f"{heading}: {val}")
                elif val:
                    desc_parts.append(val)
        desc = " ".join(desc_parts)[:3500]

        emp_type = (pos.findtext("employmentType") or "").strip()
        seniority = (pos.findtext("seniority") or "").strip()
        dept = (pos.findtext("department") or "").strip()
        rec_cat = (pos.findtext("recruitingCategory") or "").strip()
        apply_url = (pos.findtext("applyUrl") or "").strip() or f"https://{slug}.jobs.personio.{tld}/job/{ext_id}"
        is_remote = "remote" in f"{title} {location}".lower()
        tags = [t for t in (region, dept, seniority, emp_type, rec_cat) if t]

        jobs.append(
            JobPosting(
                source="personio",
                external_id=ext_id,
                company=company_name,
                title=title,
                location=location,
                url=apply_url,
                description=desc,
                published_at=parse_dt(pos.findtext("createdAt")),
                is_remote=is_remote,
                tags=tags,
            )
        )
    return jobs


async def fetch_personio(client: httpx.AsyncClient, company: Dict[str, Any]) -> List[JobPosting]:
    slug = str(company["slug"])
    tld = str(company.get("tld") or "de").strip().lstrip(".")
    url = f"https://{slug}.jobs.personio.{tld}/xml"
    resp = await client.get(url)
    if resp.status_code != 200:
        logger.warning("Personio %s (.%s) returned %s", slug, tld, resp.status_code)
        return []
    return parse_personio_xml(resp.text, company)


def parse_pinpoint_postings(data: Dict[str, Any], company: Dict[str, Any]) -> List[JobPosting]:
    """Parse Pinpoint public /postings.json payload into JobPosting objects."""
    slug = str(company["slug"])
    company_name = str(company["name"])
    region = str(company.get("region") or "").strip()
    jobs: List[JobPosting] = []

    for item in data.get("data", []) or []:
        if not isinstance(item, dict):
            continue
        title = (item.get("title") or "").strip()
        if not title:
            continue
        ext_id = str(item.get("id") or "")
        if not ext_id:
            continue

        loc_obj = item.get("location") or {}
        loc_parts = [
            str(loc_obj.get("city") or "").strip(),
            str(loc_obj.get("province") or "").strip(),
            str(loc_obj.get("country") or "").strip(),
        ]
        location = ", ".join(p for p in loc_parts if p) or str(loc_obj.get("name") or "").strip()
        workplace = str(item.get("workplace_type") or "").strip().lower()
        is_remote = workplace == "remote" or ("remote" in f"{title} {location}".lower())
        if is_remote and location and "remote" not in location.lower():
            location = f"Remote ({location})"
        elif is_remote and not location:
            location = "Remote"

        posting_url = str(item.get("url") or "").strip()
        if not posting_url:
            path = str(item.get("path") or "").strip()
            posting_url = f"https://{slug}.pinpointhq.com{path}" if path else f"https://{slug}.pinpointhq.com/"

        desc_parts = [
            strip_html(item.get("description") or "", 1500),
            strip_html(item.get("key_responsibilities") or "", 1000),
            strip_html(item.get("skills_knowledge_expertise") or "", 1000),
        ]
        desc = " ".join(p for p in desc_parts if p)[:3500]
        dept = str(((item.get("job") or {}).get("department") or {}).get("name") or "").strip()
        emp = str(item.get("employment_type_text") or item.get("employment_type") or "").strip()
        tags = [t for t in (region, dept, workplace, emp) if t]

        jobs.append(
            JobPosting(
                source="pinpoint",
                external_id=ext_id,
                company=company_name,
                title=title,
                location=location,
                url=posting_url,
                description=desc,
                published_at=parse_dt(item.get("published_at") or item.get("created_at")),
                is_remote=is_remote,
                tags=tags,
            )
        )
    return jobs


async def fetch_pinpoint(client: httpx.AsyncClient, company: Dict[str, Any]) -> List[JobPosting]:
    slug = str(company["slug"])
    url = f"https://{slug}.pinpointhq.com/postings.json"
    resp = await client.get(url)
    if resp.status_code != 200:
        logger.warning("Pinpoint %s returned %s", slug, resp.status_code)
        return []
    return parse_pinpoint_postings(resp.json(), company)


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
    """Public remote jobs JSON API across general + tech industry slices."""
    urls = (
        "https://jobicy.com/api/v2/remote-jobs?count=50",
        "https://jobicy.com/api/v2/remote-jobs?count=50&industry=engineering",
        "https://jobicy.com/api/v2/remote-jobs?count=50&industry=data-science",
        "https://jobicy.com/api/v2/remote-jobs?count=50&industry=devops-sysadmin",
    )
    jobs: List[JobPosting] = []
    seen_ids: set[str] = set()
    for url in urls:
        resp = await client.get(url)
        if resp.status_code != 200:
            logger.warning("Jobicy %s returned %s", url, resp.status_code)
            continue
        for item in resp.json().get("jobs", []):
            ext_id = str(item.get("id") or item.get("jobSlug") or "")
            if not ext_id or ext_id in seen_ids:
                continue
            seen_ids.add(ext_id)
            geo = (item.get("jobGeo") or "Worldwide").strip()
            industries = [str(x) for x in (item.get("jobIndustry") or [])[:3]]
            level = str(item.get("jobLevel") or "").strip()
            tags = [t for t in (["global-remote", level] + industries) if t]
            jobs.append(
                JobPosting(
                    source="jobicy",
                    external_id=ext_id,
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


async def fetch_workingnomads(client: httpx.AsyncClient) -> List[JobPosting]:
    """Public remote jobs JSON API from Working Nomads."""
    url = "https://www.workingnomads.com/api/exposed_jobs/"
    resp = await client.get(url)
    if resp.status_code != 200:
        logger.warning("WorkingNomads returned %s", resp.status_code)
        return []
    data = resp.json()
    if not isinstance(data, list):
        return []
    jobs: List[JobPosting] = []
    for item in data[:100]:
        if not isinstance(item, dict) or not item.get("title"):
            continue
        link = str(item.get("url") or "").strip()
        raw_tags = str(item.get("tags") or "")
        tag_list = [t.strip() for t in raw_tags.split(",") if t.strip()][:5]
        category = str(item.get("category_name") or "").strip()
        loc = str(item.get("location") or "Worldwide").strip() or "Worldwide"
        jobs.append(
            JobPosting(
                source="workingnomads",
                external_id=_short_id(link or f"{item.get('company_name', '')}:{item.get('title', '')}"),
                company=(item.get("company_name") or "").strip() or "Unknown",
                title=(item.get("title") or "").strip(),
                location=loc,
                url=link,
                description=strip_html(item.get("description") or ""),
                published_at=parse_dt(item.get("pub_date")),
                is_remote=True,
                tags=[t for t in (["global-remote", category] + tag_list) if t],
            )
        )
    return jobs


def parse_swissdevjobs_xml(xml_text: str) -> List[JobPosting]:
    """Parse SwissDevJobs public XML job feed into JobPosting objects."""
    if not xml_text or not xml_text.strip():
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        logger.warning("SwissDevJobs XML parse failed: %s", exc)
        return []

    jobs: List[JobPosting] = []
    for item in root.findall(".//job"):
        title = (item.findtext("title") or item.findtext("name") or "").strip()
        if not title:
            continue
        link = (item.findtext("url") or item.findtext("link") or item.findtext("apply_url") or "").strip()
        ext_id = str(item.attrib.get("id") or item.findtext("id") or _short_id(link or title))
        company = (item.findtext("company") or item.findtext("company-name") or "Unknown").strip()
        city = (item.findtext("city") or "").strip()
        country = (item.findtext("country") or "Switzerland").strip()
        location = ", ".join(p for p in (city, country) if p) or (item.findtext("location") or "Switzerland").strip()
        desc = strip_html(item.findtext("description") or "")
        salary = (item.findtext("salary") or "").strip()
        if salary and salary not in desc:
            desc = f"{salary} | {desc}"[:3500]
        is_remote = "remote" in f"{title} {location}".lower()
        visa = "visa" in desc.lower() or "relocation" in desc.lower() or "permit" in desc.lower()
        tags = ["eu-relocation" if visa else "eu-ch", (item.findtext("jobtype") or "").strip()]
        jobs.append(
            JobPosting(
                source="swissdevjobs",
                external_id=_short_id(ext_id),
                company=company,
                title=title,
                location=location,
                url=link,
                description=desc,
                published_at=parse_dt(item.findtext("pubdate")),
                is_remote=is_remote,
                visa_sponsorship=visa,
                tags=[t for t in tags if t],
            )
        )
    return jobs


async def fetch_swissdevjobs(client: httpx.AsyncClient) -> List[JobPosting]:
    """Public European/Swiss engineering XML job feed (~950 KB)."""
    url = "https://swissdevjobs.ch/job_feed.xml"
    resp = await client.get(url)
    if resp.status_code != 200:
        logger.warning("SwissDevJobs returned %s", resp.status_code)
        return []
    return parse_swissdevjobs_xml(resp.text)


def parse_hn_hiring_items(story_data: Dict[str, Any]) -> List[JobPosting]:
    """Parse top-level comments from a monthly 'Ask HN: Who is hiring?' Algolia item payload."""
    jobs: List[JobPosting] = []
    for child in story_data.get("children", []) or []:
        if not isinstance(child, dict):
            continue
        raw_html = child.get("text") or ""
        if not raw_html or "|" not in raw_html[:300]:
            continue
        child_id = str(child.get("id") or "")
        if not child_id:
            continue

        # Extract the first paragraph / header line before the first <p> or newline
        first_chunk = re.split(r"<p\b|<br\s*/?>|\n", raw_html, maxsplit=1, flags=re.IGNORECASE)[0]
        header = strip_html(first_chunk, max_len=300)
        parts = [p.strip() for p in header.split("|") if p.strip()]
        if len(parts) < 2:
            continue

        company = parts[0][:80]
        if not company or company.lower().startswith(("http://", "https://")):
            continue

        loc_parts: List[str] = []
        role_parts: List[str] = []
        for seg in parts[1:]:
            if seg.lower().startswith(("http://", "https://")):
                continue
            if HN_LOC_HINT_RE.search(seg):
                loc_parts.append(seg)
            else:
                role_parts.append(seg)

        location = ", ".join(loc_parts[:2])[:140]
        title = " | ".join(role_parts[:2])[:140] if role_parts else parts[1][:140]
        if not title:
            continue

        full_text = strip_html(raw_html, max_len=3500)
        is_remote = "remote" in f"{header} {location}".lower()
        visa = "visa" in full_text.lower() or "relocation" in full_text.lower()
        tags = ["hn-whoishiring"]
        if is_remote:
            tags.append("global-remote")

        jobs.append(
            JobPosting(
                source="hn:whoishiring",
                external_id=child_id,
                company=company,
                title=title,
                location=location or ("Remote" if is_remote else ""),
                url=f"https://news.ycombinator.com/item?id={child_id}",
                description=full_text,
                published_at=parse_dt(child.get("created_at")),
                is_remote=is_remote,
                visa_sponsorship=visa,
                tags=tags,
            )
        )
    return jobs


async def fetch_hn_whoishiring(client: httpx.AsyncClient) -> List[JobPosting]:
    """Fetch the latest monthly 'Ask HN: Who is hiring?' thread via Algolia free JSON API."""
    search_url = "https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=6"
    resp = await client.get(search_url)
    if resp.status_code != 200:
        logger.warning("HN Algolia search returned %s", resp.status_code)
        return []
    story_id = ""
    for hit in resp.json().get("hits", []) or []:
        title = str(hit.get("title") or "")
        if "who is hiring?" in title.lower():
            story_id = str(hit.get("objectID") or "")
            break
    if not story_id:
        logger.warning("No 'Ask HN: Who is hiring?' story found via Algolia")
        return []

    item_resp = await client.get(f"https://hn.algolia.com/api/v1/items/{story_id}")
    if item_resp.status_code != 200:
        logger.warning("HN Algolia item %s returned %s", story_id, item_resp.status_code)
        return []
    return parse_hn_hiring_items(item_resp.json())


def parse_jooble_queries(raw_queries: Sequence[str] | None) -> List[Tuple[str, str]]:
    """Parse 'keywords@location' query strings into (keywords, location) tuples."""
    source_queries = raw_queries if raw_queries is not None else DEFAULT_JOOBLE_QUERIES
    parsed: List[Tuple[str, str]] = []
    for entry in source_queries:
        cleaned = str(entry).strip()
        if not cleaned:
            continue
        if "@" in cleaned:
            kw, loc = cleaned.split("@", 1)
            kw, loc = kw.strip(), loc.strip()
        else:
            kw, loc = cleaned, ""
        if kw:
            parsed.append((kw, loc))
    return parsed


def parse_jooble_response(data: Dict[str, Any], query_location: str = "") -> List[JobPosting]:
    """Parse Jooble Official REST API JSON response into JobPosting objects."""
    jobs: List[JobPosting] = []
    for item in data.get("jobs", []) or []:
        if not isinstance(item, dict):
            continue
        title = (item.get("title") or "").strip()
        if not title:
            continue
        link = str(item.get("link") or "").strip()
        ext_id = str(item.get("id") or _short_id(link or title))
        company = (item.get("company") or item.get("source") or "Unknown").strip()
        location = (item.get("location") or query_location or "").strip()
        snippet = strip_html(item.get("snippet") or "")
        job_type = str(item.get("type") or "").strip()
        orig_source = str(item.get("source") or "").strip()
        is_remote = "remote" in f"{title} {location} {query_location}".lower()
        tags = [t for t in ("jooble", query_location.lower(), orig_source, job_type) if t]

        jobs.append(
            JobPosting(
                source="jooble",
                external_id=ext_id,
                company=company,
                title=title,
                location=location,
                url=link,
                description=snippet,
                published_at=parse_dt(item.get("updated")),
                is_remote=is_remote,
                tags=tags,
            )
        )
    return jobs


async def fetch_jooble(
    client: httpx.AsyncClient,
    api_key: str,
    queries: Sequence[str] | None = None,
) -> List[JobPosting]:
    """Fetch jobs from the Jooble Official REST API (opt-in via JOOBLE_API_KEY)."""
    key = (api_key or "").strip()
    if not key:
        logger.info("Jooble API skipped (JOOBLE_API_KEY not set)")
        return []

    parsed_queries = parse_jooble_queries(queries)
    url = f"https://jooble.org/api/{key}"
    all_jobs: List[JobPosting] = []
    seen_ids: set[str] = set()

    for keywords, location in parsed_queries:
        payload: Dict[str, Any] = {"keywords": keywords, "page": "1"}
        if location:
            payload["location"] = location
        try:
            resp = await client.post(url, json=payload)
        except Exception as exc:
            logger.warning("Jooble query '%s@%s' failed: %s", keywords, location, exc)
            continue
        if resp.status_code != 200:
            logger.warning("Jooble query '%s@%s' returned %s", keywords, location, resp.status_code)
            continue
        try:
            data = resp.json()
        except ValueError as exc:
            logger.warning("Jooble query '%s@%s' returned invalid JSON: %s", keywords, location, exc)
            continue
        for job in parse_jooble_response(data, query_location=location):
            if job.external_id not in seen_ids:
                seen_ids.add(job.external_id)
                all_jobs.append(job)

    return all_jobs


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
    jooble_api_key: str = "",
    jooble_queries: Sequence[str] | None = None,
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
            ("smartrecruiters", fetch_smartrecruiters),
            ("teamtailor", fetch_teamtailor),
            ("recruitee", fetch_recruitee),
            ("personio", fetch_personio),
            ("pinpoint", fetch_pinpoint),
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
            ("workingnomads", fetch_workingnomads),
            ("swissdevjobs", fetch_swissdevjobs),
            ("hn_whoishiring", fetch_hn_whoishiring),
        ):
            if feeds.get(name):
                tasks.append(_bounded(f"feed/{name}", lambda f=fn: f(client)))

        for rss_cfg in cfg.get("rss_feeds", []):
            if rss_cfg.get("enabled", True):
                slug = rss_cfg.get("slug") or rss_cfg.get("name") or "rss"
                tasks.append(_bounded(f"rss/{slug}", lambda rc=rss_cfg: fetch_rss_feed(client, rc)))

        if jooble_api_key.strip():
            tasks.append(
                _bounded(
                    "api/jooble",
                    lambda key=jooble_api_key, q=jooble_queries: fetch_jooble(client, key, q),
                )
            )
        else:
            logger.info("Jooble API skipped (JOOBLE_API_KEY not set)")

        results = await asyncio.gather(*tasks)

    all_jobs: List[JobPosting] = []
    for batch in results:
        all_jobs.extend(batch)
    return all_jobs


def collect_all(
    companies_path: Path,
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
    jooble_api_key: str = "",
    jooble_queries: Sequence[str] | None = None,
) -> List[JobPosting]:
    """Synchronous CLI wrapper over concurrent async collection."""
    return asyncio.run(
        collect_all_async(
            companies_path,
            max_concurrency=max_concurrency,
            jooble_api_key=jooble_api_key,
            jooble_queries=jooble_queries,
        )
    )
