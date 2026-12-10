from __future__ import annotations

import hashlib
import html
import imaplib
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email import message_from_bytes
from email.header import decode_header
from email.message import Message
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

from .config import Settings
from .models import JobPosting

logger = logging.getLogger(__name__)

# Noise link labels that should never be treated as job titles
_BOILERPLATE_LINK_RE = re.compile(
    r"^(unsubscribe|manage\s+alerts?|see\s+all(\s+jobs)?|view\s+all(\s+jobs)?|view\s+more|"
    r"show\s+more|apply(\s+now)?|easy\s+apply|learn\s+more|privacy(\s+policy)?|help(\s+center)?|"
    r"terms|settings|download\s+the\s+app|get\s+the\s+app|sign\s+in|log\s+in|"
    r"t[üu]m\s+ilanlar[ıi]\s+g[öo]r|hepsini\s+g[öo]r|ba[şs]vur|hemen\s+ba[şs]vur|"
    r"bildirim\s+ayarlar[ıi]|abonelikten\s+[çc][ıi]k|detaylar?[ıi]?\s+g[öo]r|"
    r"ilan[ıi]\s+incele|devam[ıi]n[ıi]\s+oku)$",
    re.IGNORECASE,
)

# Provider URL matchers
_LINKEDIN_JOB_RE = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(\d+)", re.IGNORECASE)
_KARIYER_JOB_RE = re.compile(r"kariyer\.net/(?:is-ilani/|ilan/|job|click|redirect)", re.IGNORECASE)
_INDEED_JOB_RE = re.compile(r"indeed\.com/(?:rc/clk|pagead/clk|viewjob|m/basecamp/viewjob|clk)", re.IGNORECASE)
_JOOBLE_JOB_RE = re.compile(r"jooble\.(?:org|com)/(?:desc/|jdp/|away/|redir)", re.IGNORECASE)
_ISKUR_JOB_RE = re.compile(r"iskur\.gov\.tr/.*(?:ilan|uiID=|Istihdam|IsIlan)", re.IGNORECASE)

_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"'\)\]]+", re.IGNORECASE)

# IMAP search terms per provider (matches Gmail From headers)
_IMAP_SENDER_DOMAINS: Tuple[str, ...] = (
    "linkedin.com",
    "kariyer.net",
    "indeed.com",
    "jooble.org",
    "jooble.com",
    "iskur.gov.tr",
)


def _short_id(raw: str) -> str:
    cleaned = raw.strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 48 and "://" not in cleaned:
        return cleaned
    return hashlib.sha1(cleaned.encode("utf-8")).hexdigest()[:16]


def _decode_mime_header(value: str | None) -> str:
    if not value:
        return ""
    parts: List[str] = []
    for chunk, charset in decode_header(value):
        if isinstance(chunk, bytes):
            try:
                parts.append(chunk.decode(charset or "utf-8", errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def _parse_email_date(msg: Message) -> datetime:
    raw = msg.get("Date")
    if raw:
        try:
            dt = parsedate_to_datetime(raw)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except Exception:
            pass
    return datetime.now(timezone.utc)


def _extract_bodies(msg: Message) -> Tuple[str, str]:
    """Return (html_body, text_body) decoded from a MIME Message."""
    html_parts: List[str] = []
    text_parts: List[str] = []

    def _decode_part(part: Message) -> str:
        payload = part.get_payload(decode=True)
        if payload is None:
            raw_payload = part.get_payload()
            return raw_payload if isinstance(raw_payload, str) else ""
        charset = part.get_content_charset() or "utf-8"
        try:
            return payload.decode(charset, errors="replace")
        except LookupError:
            return payload.decode("utf-8", errors="replace")

    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_maintype() == "multipart":
                continue
            disp = (part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            ctype = part.get_content_type().lower()
            if ctype == "text/html":
                html_parts.append(_decode_part(part))
            elif ctype == "text/plain":
                text_parts.append(_decode_part(part))
    else:
        ctype = msg.get_content_type().lower()
        decoded = _decode_part(msg)
        if ctype == "text/html":
            html_parts.append(decoded)
        else:
            text_parts.append(decoded)

    return "\n".join(html_parts), "\n".join(text_parts)


def identify_alert_source(sender: str, subject: str = "") -> Optional[str]:
    """Map an email From/Subject header to a normalized job-scout email source tag."""
    _, addr = parseaddr(sender or "")
    sender_lower = f"{sender} {addr}".lower()
    subject_lower = (subject or "").lower()

    if "linkedin.com" in sender_lower:
        if (
            "jobalerts-noreply@linkedin.com" in sender_lower
            or "jobs-noreply@linkedin.com" in sender_lower
            or "jobs-listings@linkedin.com" in sender_lower
            or any(kw in subject_lower for kw in ("job alert", "new jobs", "iş ilanı", "is ilani", "jobs matching", "yeni iş"))
        ):
            return "email:linkedin"
        return None
    if "kariyer.net" in sender_lower:
        return "email:kariyernet"
    if "indeed.com" in sender_lower:
        return "email:indeed"
    if "jooble.org" in sender_lower or "jooble.com" in sender_lower:
        return "email:jooble"
    if "iskur.gov.tr" in sender_lower:
        return "email:iskur"
    return None


@dataclass
class _HtmlToken:
    kind: str  # "link" | "text"
    text: str
    href: str = ""


class _AlertHTMLParser(HTMLParser):
    """Lightweight stdlib HTML parser that preserves reading-order links and text lines."""

    _BLOCK_TAGS = frozenset(
        {"p", "div", "tr", "td", "th", "li", "br", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "table"}
    )
    _SKIP_TAGS = frozenset({"style", "script", "head", "title", "noscript"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tokens: List[_HtmlToken] = []
        self._skip_depth = 0
        self._in_link = False
        self._link_href = ""
        self._link_buf: List[str] = []
        self._text_buf: List[str] = []

    def _flush_text(self) -> None:
        raw = re.sub(r"\s+", " ", "".join(self._text_buf)).strip()
        self._text_buf.clear()
        if raw:
            self.tokens.append(_HtmlToken(kind="text", text=raw))

    def _flush_link(self) -> None:
        raw = re.sub(r"\s+", " ", "".join(self._link_buf)).strip()
        href = html.unescape(self._link_href).strip()
        self._link_buf.clear()
        self._link_href = ""
        self._in_link = False
        if href.lower().startswith(("http://", "https://")) and raw:
            self.tokens.append(_HtmlToken(kind="link", text=raw, href=href))

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t in self._BLOCK_TAGS:
            if self._in_link:
                self._link_buf.append(" | ")
            else:
                self._flush_text()
        if t == "a":
            self._flush_text()
            attr_map = dict(attrs)
            href = (attr_map.get("href") or "").strip()
            if href:
                self._in_link = True
                self._link_href = href
                self._link_buf.clear()

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if t == "a" and self._in_link:
            self._flush_link()
        elif t in self._BLOCK_TAGS and not self._in_link:
            self._flush_text()

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_link:
            self._link_buf.append(data)
        else:
            self._text_buf.append(data)

    def close(self) -> None:
        super().close()
        if self._in_link:
            self._flush_link()
        self._flush_text()


def _parse_html_tokens(html_body: str) -> List[_HtmlToken]:
    parser = _AlertHTMLParser()
    parser.feed(html_body)
    parser.close()
    return parser.tokens


def _normalize_url_and_id(source: str, raw_url: str) -> Optional[Tuple[str, str]]:
    """Validate provider URL and return (clean_url, external_id), or None if not a job link."""
    url = raw_url.strip()
    if not url.lower().startswith(("http://", "https://")):
        return None

    if source == "email:linkedin":
        m = _LINKEDIN_JOB_RE.search(url)
        if not m:
            return None
        job_id = m.group(1)
        return f"https://www.linkedin.com/jobs/view/{job_id}/", job_id

    if source == "email:kariyernet":
        if not _KARIYER_JOB_RE.search(url):
            return None
        # Strip tracking query params on direct is-ilani URLs; preserve query on redirect URLs
        parts = urlsplit(url)
        if "/is-ilani/" in parts.path.lower():
            clean = f"{parts.scheme}://{parts.netloc}{parts.path}"
            return clean, _short_id(clean)
        return url, _short_id(url)

    if source == "email:indeed":
        if not _INDEED_JOB_RE.search(url):
            return None
        qs = parse_qs(urlsplit(url).query)
        jk = (qs.get("jk") or qs.get("vjk") or [""])[0].strip()
        if jk:
            return f"https://www.indeed.com/viewjob?jk={jk}", jk
        return url, _short_id(url)

    if source == "email:jooble":
        if not _JOOBLE_JOB_RE.search(url):
            return None
        parts = urlsplit(url)
        m = re.search(r"/(?:desc|jdp)/(\d+)", parts.path)
        ext_id = m.group(1) if m else _short_id(url)
        clean = f"{parts.scheme}://{parts.netloc}{parts.path}" if m else url
        return clean, ext_id

    if source == "email:iskur":
        if not _ISKUR_JOB_RE.search(url):
            return None
        qs = parse_qs(urlsplit(url).query)
        ui_id = (qs.get("uiID") or qs.get("id") or [""])[0].strip()
        return url, ui_id or _short_id(url)

    return None


def _split_company_location(lines: List[str], default_location: str = "") -> Tuple[str, str, str]:
    """Infer (company, location, snippet) from trailing text tokens after a job link."""
    cleaned: List[str] = []
    for line in lines:
        s = re.sub(r"\s+", " ", line).strip(" ·|-•\u00b7")
        if not s or _BOILERPLATE_LINK_RE.match(s):
            continue
        cleaned.append(s)

    if not cleaned:
        return "Unknown", default_location, ""

    first = cleaned[0]
    company = "Unknown"
    location = default_location
    extra_lines = cleaned[1:]

    # Common single-line pattern: "Acme Corp · Istanbul, Türkiye (Hybrid)" or "Acme - Ankara"
    for sep in (" · ", " • ", " | ", " - ", " — "):
        if sep in first:
            left, right = first.split(sep, 1)
            if left.strip() and right.strip():
                company = left.strip()
                location = right.strip()
                snippet = " ".join(extra_lines)[:600]
                return company, location, snippet

    company = first
    if extra_lines:
        location = extra_lines[0]
        snippet = " ".join(extra_lines[1:])[:600]
    else:
        snippet = ""

    return company, location or default_location, snippet


def _default_location_for(source: str, url: str) -> str:
    if source in ("email:kariyernet", "email:iskur"):
        return "Turkey"
    if source == "email:jooble" and "tr.jooble.org" in url.lower():
        return "Turkey"
    return ""


def _default_region_tag(source: str, url: str, location: str) -> str:
    loc_low = location.lower()
    if (
        source in ("email:kariyernet", "email:iskur")
        or "tr.jooble.org" in url.lower()
        or any(tok in loc_low for tok in ("turkey", "türkiye", "turkiye", "istanbul", "ankara", "izmir"))
    ):
        return "tr"
    return "email-alert"


def _parse_html_alert(
    source: str,
    html_body: str,
    email_dt: datetime,
    subject: str,
) -> List[JobPosting]:
    tokens = _parse_html_tokens(html_body)
    if not tokens:
        return []

    jobs: List[JobPosting] = []
    seen_ids: set[str] = set()

    for idx, tok in enumerate(tokens):
        if tok.kind != "link":
            continue
        normalized = _normalize_url_and_id(source, tok.href)
        if normalized is None:
            continue
        clean_url, ext_id = normalized
        if not ext_id or ext_id in seen_ids:
            continue

        raw_link_text = tok.text.strip()
        if not raw_link_text or len(raw_link_text) < 3 or _BOILERPLATE_LINK_RE.match(raw_link_text):
            continue

        # Gather up to 4 following text tokens before the next job link
        trailing: List[str] = []
        for nxt in tokens[idx + 1 : idx + 8]:
            if nxt.kind == "link":
                if _normalize_url_and_id(source, nxt.href) is not None:
                    break
                # Secondary non-job link (e.g., company name link) can still carry text context
                if not _BOILERPLATE_LINK_RE.match(nxt.text):
                    trailing.append(nxt.text)
            else:
                trailing.append(nxt.text)
            if len(trailing) >= 4:
                break

        # Handle multi-part anchor text (e.g. "Junior Python Engineer | Acme Corp | Istanbul, Turkey")
        title = raw_link_text
        if " | " in raw_link_text:
            parts = [p.strip() for p in raw_link_text.split(" | ") if p.strip()]
            title = parts[0]
            trailing = parts[1:] + trailing

        if len(title) < 3 or _BOILERPLATE_LINK_RE.match(title):
            continue

        default_loc = _default_location_for(source, clean_url)
        company, location, snippet = _split_company_location(trailing, default_location=default_loc)
        desc = " | ".join(p for p in (subject, snippet) if p)[:1500]
        is_remote = any(
            kw in f"{title} {location} {snippet}".lower()
            for kw in ("remote", "uzaktan", "evden çalışma", "evden calisma", "worldwide")
        )
        region_tag = _default_region_tag(source, clean_url, location)

        seen_ids.add(ext_id)
        jobs.append(
            JobPosting(
                source=source,
                external_id=ext_id,
                company=company,
                title=title,
                location=location,
                url=clean_url,
                description=desc,
                published_at=email_dt,
                is_remote=is_remote,
                tags=[source, region_tag],
            )
        )

    return jobs


def _parse_text_alert(
    source: str,
    text_body: str,
    email_dt: datetime,
    subject: str,
) -> List[JobPosting]:
    """Fallback plain-text parser for alert emails without usable HTML cards."""
    if not text_body or not text_body.strip():
        return []
    lines = [line.strip() for line in text_body.splitlines()]
    jobs: List[JobPosting] = []
    seen_ids: set[str] = set()

    for idx, line in enumerate(lines):
        if not line:
            continue
        for match in _URL_IN_TEXT_RE.finditer(line):
            raw_url = match.group(0).rstrip(".,;:")
            normalized = _normalize_url_and_id(source, raw_url)
            if normalized is None:
                continue
            clean_url, ext_id = normalized
            if not ext_id or ext_id in seen_ids:
                continue

            # Look back up to 3 non-empty lines for title / company / location
            prev_lines: List[str] = []
            for back in range(idx - 1, max(-1, idx - 6), -1):
                cand = lines[back]
                if not cand:
                    if prev_lines:
                        break
                    continue
                if _URL_IN_TEXT_RE.search(cand):
                    break
                if _BOILERPLATE_LINK_RE.match(cand):
                    continue
                prev_lines.append(cand)
                if len(prev_lines) >= 3:
                    break
            prev_lines.reverse()

            # Check if text on the same line before the URL contains the title
            before_url = line[: match.start()].strip(" -:|>")
            if before_url and not _BOILERPLATE_LINK_RE.match(before_url):
                prev_lines.append(before_url)

            if not prev_lines:
                continue

            title = prev_lines[0]
            default_loc = _default_location_for(source, clean_url)
            company, location, snippet = _split_company_location(prev_lines[1:], default_location=default_loc)
            is_remote = any(
                kw in f"{title} {location} {snippet}".lower()
                for kw in ("remote", "uzaktan", "evden çalışma", "evden calisma", "worldwide")
            )
            region_tag = _default_region_tag(source, clean_url, location)

            seen_ids.add(ext_id)
            jobs.append(
                JobPosting(
                    source=source,
                    external_id=ext_id,
                    company=company,
                    title=title,
                    location=location,
                    url=clean_url,
                    description=" | ".join(p for p in (subject, snippet) if p)[:1500],
                    published_at=email_dt,
                    is_remote=is_remote,
                    tags=[source, region_tag],
                )
            )

    return jobs


def parse_alert_email_message(msg: Message) -> List[JobPosting]:
    """Parse a single MIME email Message into JobPosting objects if it is a known job alert."""
    sender = _decode_mime_header(msg.get("From"))
    subject = _decode_mime_header(msg.get("Subject"))
    source = identify_alert_source(sender, subject)
    if not source:
        return []

    email_dt = _parse_email_date(msg)
    html_body, text_body = _extract_bodies(msg)

    jobs = _parse_html_alert(source, html_body, email_dt, subject) if html_body else []
    if not jobs and text_body:
        jobs = _parse_text_alert(source, text_body, email_dt, subject)
    return jobs


def parse_alert_email_bytes(raw_bytes: bytes) -> List[JobPosting]:
    """Parse raw RFC822 email bytes into JobPosting objects."""
    msg = message_from_bytes(raw_bytes)
    return parse_alert_email_message(msg)


def _format_imap_since(lookback_days: int) -> str:
    since_dt = datetime.now(timezone.utc) - timedelta(days=max(1, lookback_days))
    months = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    return f"{since_dt.day:02d}-{months[since_dt.month - 1]}-{since_dt.year}"


def fetch_email_alert_jobs(settings: Settings) -> List[JobPosting]:
    """Connect read-only (EXAMINE) to Gmail IMAP and ingest recent job alert emails.

    Gracefully skips when JOB_ALERT_IMAP_ENABLED is false or credentials are unset.
    """
    if not settings.job_alert_imap_enabled:
        logger.debug("Gmail job-alert IMAP ingestion disabled (JOB_ALERT_IMAP_ENABLED=false)")
        return []

    if not (settings.job_alert_imap_user and settings.job_alert_imap_password):
        logger.warning(
            "JOB_ALERT_IMAP_ENABLED=true but GMAIL_USER/GMAIL_APP_PASSWORD (or SMTP_*) are not set; skipping IMAP."
        )
        return []

    since_str = _format_imap_since(settings.job_alert_lookback_days)
    all_jobs: List[JobPosting] = []
    seen_keys: set[str] = set()
    by_source: Dict[str, int] = {}

    conn: Optional[imaplib.IMAP4_SSL] = None
    try:
        conn = imaplib.IMAP4_SSL(settings.job_alert_imap_host, settings.job_alert_imap_port, timeout=15)
        conn.login(settings.job_alert_imap_user, settings.job_alert_imap_password)
        status, _ = conn.select(settings.job_alert_imap_folder, readonly=True)  # EXAMINE (read-only)
        if status != "OK":
            logger.warning("IMAP EXAMINE failed for folder '%s': %s", settings.job_alert_imap_folder, status)
            return []

        matched_msg_ids: List[bytes] = []
        seen_msg_ids: set[bytes] = set()
        for domain in _IMAP_SENDER_DOMAINS:
            typ, data = conn.search(None, "SINCE", since_str, "FROM", f'"{domain}"')
            if typ != "OK" or not data or not data[0]:
                continue
            for mid in data[0].split():
                if mid not in seen_msg_ids:
                    seen_msg_ids.add(mid)
                    matched_msg_ids.append(mid)

        logger.info(
            "IMAP EXAMINE '%s' (since %s): %d candidate alert emails found",
            settings.job_alert_imap_folder,
            since_str,
            len(matched_msg_ids),
        )

        for mid in matched_msg_ids:
            typ, msg_data = conn.fetch(mid, "(BODY.PEEK[])")
            if typ != "OK" or not msg_data:
                continue
            raw_bytes = b""
            for part in msg_data:
                if isinstance(part, tuple) and isinstance(part[1], (bytes, bytearray)):
                    raw_bytes = bytes(part[1])
                    break
            if not raw_bytes:
                continue
            for job in parse_alert_email_bytes(raw_bytes):
                if job.job_key not in seen_keys:
                    seen_keys.add(job.job_key)
                    all_jobs.append(job)
                    by_source[job.source] = by_source.get(job.source, 0) + 1

        logger.info("IMAP job alerts ingested: %d jobs %s", len(all_jobs), by_source)
    except Exception as exc:
        logger.warning("Gmail IMAP job-alert ingestion failed: %s", exc)
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass

    return all_jobs
