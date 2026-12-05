from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import List, Tuple

from .models import JobPosting

# Hard exclusions in title (seniority / non-engineering)
SENIOR_TITLE_RE = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|director|vp|vice president|head of|chief|architect|manager|distinguished|fellow|iii|iv|v)\b",
    re.IGNORECASE,
)

NON_TECH_TITLE_RE = re.compile(
    r"\b(sales|account executive|marketing|recruiter|recruiting|talent|people ops|hr|human resources|legal|counsel|finance|accountant|payroll|customer support|customer success|product designer|ux designer|graphic designer|copywriter|content writer|content creator|video editor|ai[- ]?editor|creator|animator|illustrator|social media|community manager|seo|journalist|consultant|regulatory|compliance|sdr|bdr|partnerships|business development|office manager|executive assistant)\b",
    re.IGNORECASE,
)

# Role inclusion keywords (AI/ML, Python, Backend, Data, Software Eng)
ROLE_INCLUDE_RE = re.compile(
    r"\b(ai|ml|machine learning|deep learning|computer vision|nlp|llm|data scientist|data engineer|data analyst|mlops|python|backend|back-end|software engineer|software developer|full[- ]?stack|applied scientist|research engineer|ai engineer|graduate engineer|new grad|devops|platform engineer|systems engineer|linux|yapay zeka|yazilim|yazılım|veri bilimi|veri muhendisi|veri mühendisi|geliştirici|gelistirici)\b",
    re.IGNORECASE,
)

US_ONLY_RE = re.compile(
    r"(us[- ]only|united states only|usa only|uk[- ]only|canada[- ]only|germany[- ]only|france[- ]only|must be located in the (u\.?s\.?|uk|united kingdom|canada)|authorized to work in the (us|u\.s\.|united states|uk|canada) without sponsorship|u\.s\. citizenship|us citizen|security clearance|ts/sci|within the united states|within the uk|only within the us|remote[,:\s\-]+(united kingdom|uk|canada|united states|usa|us|brazil|india|australia|japan)\b)",
    re.IGNORECASE,
)

US_CITY_OR_COUNTRY_RE = re.compile(
    r"\b(san francisco|sf|new york|nyc|seattle|austin|boston|los angeles|chicago|mountain view|palo alto|menlo park|cupertino|sunnyvale|cambridge,\s*us|united states|usa|us/canada|u\.s\./canada)\b",
    re.IGNORECASE,
)

# Case-sensitive 2-letter US state codes after a comma (excludes ambiguous ISO country codes like DE unless US context)
US_STATE_CODE_RE = re.compile(
    r",\s*(AL|AK|AZ|AR|CA|CO|CT|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY)\b"
)

GERMANY_OR_EU_DE_RE = re.compile(
    r"\b(germany|deutschland|berlin|munich|münchen|hamburg|frankfurt|cologne|köln|stuttgart|düsseldorf|leipzig|dresden|europe|eu|emea)\b|^(remote[,\s\-]+de|de)$",
    re.IGNORECASE,
)

US_DELAWARE_RE = re.compile(
    r",\s*DE(?:\s*,\s*(?:US|USA|United States))?\b"
)


def is_us_location(loc: str) -> bool:
    if not loc:
        return False
    if US_CITY_OR_COUNTRY_RE.search(loc):
        return True
    if US_STATE_CODE_RE.search(loc):
        # Avoid matching non-US ISO country codes like "Bengaluru, IN" or "Toronto, ON"
        if re.search(r"\b(india|bengaluru|bangalore|hyderabad|mumbai|delhi|pune)\b", loc, re.IGNORECASE):
            return False
        return True
    if US_DELAWARE_RE.search(loc) and not GERMANY_OR_EU_DE_RE.search(loc):
        return True
    return False

HIGH_EXP_RE = re.compile(
    r"\b([4-9]|1\d)\+?\s*(years?|yrs?)\s+(of\s+)?(experience|professional|industry|software|engineering|ml|python|backend|full[- ]?stack)",
    re.IGNORECASE,
)

SINGLE_COUNTRY_NON_TR_RE = re.compile(
    r"^(remote[,\s\-]+)?(united kingdom|uk|poland|germany|france|spain|portugal|italy|netherlands|sweden|finland|norway|denmark|ireland|austria|switzerland|belgium|czechia|czech republic|romania|hungary|greece|berlin|munich|london|paris|amsterdam|warsaw|krakow|madrid|barcelona|dublin|stockholm|zurich|vienna)$",
    re.IGNORECASE,
)

VISA_RE = re.compile(
    r"(visa sponsor|relocation (support|assistance|package)|work permit|blue card|sponsoring visa)",
    re.IGNORECASE,
)

EMEA_GLOBAL_RE = re.compile(
    r"\b(remote|worldwide|anywhere|global|emea|europe|eu|germany|netherlands|uk|ireland|estonia|poland|spain|portugal|france|sweden|finland|austria|switzerland|czech|berlin|amsterdam|london|dublin|tallinn)\b",
    re.IGNORECASE,
)

TR_COUNTRY_RE = re.compile(r"\b(turkey|türkiye|turkiye)\b", re.IGNORECASE)
TR_TARGET_CITIES_RE = re.compile(
    r"\b(izmir|i̇zmir|ankara|istanbul|i̇stanbul|eskisehir|eskişehir|aydin|aydın|mugla|muğla|milas|bodrum|denizli|manisa|antalya)\b",
    re.IGNORECASE,
)

JUNIOR_SIGNAL_RE = re.compile(
    r"\b(junior|jr\.?|entry[- ]?level|graduate|new grad|intern|internship|associate|early career|0-2|1-2|1-3|stajyer|yeni mezun)\b",
    re.IGNORECASE,
)

STACK_SIGNALS = [
    ("pytorch", 10),
    ("python", 10),
    ("scikit-learn", 6),
    ("fastapi", 8),
    ("docker", 8),
    ("linux", 6),
    ("sql", 5),
    ("postgresql", 6),
    ("postgres", 5),
    ("opencv", 6),
    ("computer vision", 7),
    ("nlp", 6),
    ("llm", 6),
    ("rag", 5),
    ("mlops", 6),
    ("machine learning", 8),
    ("deep learning", 7),
    ("rest api", 5),
    ("git", 3),
]


def classify_and_filter(
    jobs: List[JobPosting],
    max_age_days: int = 7,
) -> Tuple[List[JobPosting], dict]:
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=max_age_days)
    stats = {
        "total_fetched": len(jobs),
        "dropped_old": 0,
        "dropped_senior": 0,
        "dropped_non_tech": 0,
        "dropped_irrelevant_role": 0,
        "dropped_us_only": 0,
        "dropped_high_exp": 0,
        "dropped_region": 0,
        "kept": 0,
    }
    kept: List[JobPosting] = []
    seen_title_company: set[tuple[str, str]] = set()

    for job in jobs:
        dedup_sig = (job.company.lower().strip(), job.title.lower().strip())
        if dedup_sig in seen_title_company:
            continue
        title = job.title or ""
        loc = job.location or ""
        desc = job.description or ""
        combined = f"{title} {loc} {desc}"

        # 1. Age filter
        if job.published_at is not None:
            if job.published_at < cutoff:
                stats["dropped_old"] += 1
                continue
            age_hours = (now - job.published_at).total_seconds() / 3600.0
            if age_hours <= 24:
                job.freshness_tag = "<24h"
            elif age_hours <= 48:
                job.freshness_tag = "<48h"
            else:
                job.freshness_tag = f"{int(age_hours // 24)}d"
        else:
            job.freshness_tag = "unknown"

        # 2. Seniority & non-tech hard exclusions
        if SENIOR_TITLE_RE.search(title):
            stats["dropped_senior"] += 1
            continue
        if NON_TECH_TITLE_RE.search(title):
            stats["dropped_non_tech"] += 1
            continue
        if not ROLE_INCLUDE_RE.search(title) and not (
            ROLE_INCLUDE_RE.search(desc[:400]) and JUNIOR_SIGNAL_RE.search(title)
        ):
            stats["dropped_irrelevant_role"] += 1
            continue

        # 3. US-only & 5+ years experience hard exclusions
        if US_ONLY_RE.search(loc) or US_ONLY_RE.search(desc):
            stats["dropped_us_only"] += 1
            continue
        if HIGH_EXP_RE.search(desc) and not JUNIOR_SIGNAL_RE.search(title):
            stats["dropped_high_exp"] += 1
            continue

        # 4. Visa signal + 3-Tier geographic classification
        if VISA_RE.search(desc):
            job.visa_sponsorship = True

        loc_lower = loc.lower()
        is_tr = bool(TR_COUNTRY_RE.search(loc) or TR_TARGET_CITIES_RE.search(loc))
        is_tr_city = bool(TR_TARGET_CITIES_RE.search(loc))
        is_remote = job.is_remote or ("remote" in loc_lower) or ("worldwide" in loc_lower) or ("anywhere" in loc_lower)
        job.is_remote = is_remote

        if is_tr and is_remote:
            job.tier = "Katman 2 (TR Remote)"
        elif is_tr_city:
            job.tier = "Katman 3 (TR Ofis/Hibrit)"
        elif (is_remote or job.visa_sponsorship) and (
            EMEA_GLOBAL_RE.search(loc) or not loc or "worldwide" in loc_lower or "anywhere" in loc_lower or "emea" in " ".join(job.tags).lower() or "global" in " ".join(job.tags).lower() or "eu" in " ".join(job.tags).lower()
        ):
            # Exclude US-based locations (H-1B lottery makes new-grad direct US on-site unrealistic) unless explicitly worldwide/EMEA
            if is_us_location(loc) and "worldwide" not in loc_lower and "emea" not in loc_lower and "europe" not in loc_lower and "global" not in loc_lower:
                stats["dropped_us_only"] += 1
                continue
            # Exclude single-country non-TR locations (e.g. "Remote, Poland" or "United Kingdom") unless visa/relocation is offered
            if SINGLE_COUNTRY_NON_TR_RE.match(loc.strip()) and not job.visa_sponsorship:
                stats["dropped_region"] += 1
                continue
            job.tier = "Katman 1 (Global/EU Remote & Visa)"
        else:
            stats["dropped_region"] += 1
            continue

        # 5. Deterministic pre-score (0-100)
        score = 35
        if job.tier.startswith("Katman 1"):
            score += 12
        elif job.tier.startswith("Katman 2"):
            score += 10
        else:
            score += 6

        if job.freshness_tag == "<24h":
            score += 12
        elif job.freshness_tag == "<48h":
            score += 8

        if JUNIOR_SIGNAL_RE.search(title):
            score += 18
        elif JUNIOR_SIGNAL_RE.search(desc[:1000]):
            score += 8

        if job.visa_sponsorship:
            score += 10

        lower_all = combined.lower()
        stack_pts = 0
        for kw, pts in STACK_SIGNALS:
            if kw in lower_all:
                stack_pts += pts
        score += min(stack_pts, 30)

        job.pre_score = min(score, 100)
        seen_title_company.add(dedup_sig)
        kept.append(job)

    kept.sort(key=lambda j: (j.pre_score, j.freshness_tag == "<24h"), reverse=True)
    stats["kept"] = len(kept)
    return kept, stats
