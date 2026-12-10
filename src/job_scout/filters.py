from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import List, Tuple

from .models import JobPosting

# Hard exclusions in title (seniority / internship / non-engineering)
SENIOR_TITLE_RE = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|director|vp|vice president|head of|chief|architect|manager|distinguished|fellow|iii|iv|v)\b",
    re.IGNORECASE,
)

INTERN_TITLE_RE = re.compile(
    r"\b("
    r"intern|interns|internship|internships|"
    r"working student|werkstudent(?:in)?|"
    r"praktikum|praktikant(?:in)?|"
    r"co-op|stajyer|stajyeri|staj|"
    r"summer analyst|summer associate|student worker|student assistant"
    r")\b",
    re.IGNORECASE,
)

NON_TECH_TITLE_RE = re.compile(
    r"\b(sales|account executive|marketing|marketer|recruiter|recruiting|talent|people ops|hr|human resources|legal|counsel|finance|accountant|payroll|customer support|customer success|product designer|ux designer|graphic designer|copywriter|content writer|content creator|video editor|ai[- ]?editor|creator|animator|illustrator|social media|community manager|seo|journalist|consultant|regulatory|compliance|sdr|bdr|partnerships|business development|office manager|executive assistant)\b",
    re.IGNORECASE,
)

# Role inclusion keywords (AI/ML, Software, Backend, Data, Cloud/SRE, QA, Embedded, Security, IT/Bilişim)
ROLE_INCLUDE_RE = re.compile(
    r"(?:"
    r"\b("
    r"ai|ml|ai/ml|genai|gen[- ]?ai|generative ai|artificial intelligence|machine learning|deep learning|computer vision|nlp|llm|mlops|"
    r"data scientist|data science|data engineer|data analyst|data analytics|analytics engineer|bi engineer|bi developer|business intelligence|"
    r"python|backend|back-end|backendengineer|frontend|front-end|full[- ]?stack|fullstack|"
    r"software engineer|software engineering|software developer|software development|software programmer|software specialist|sde|"
    r"programmer|programming|web developer|mobile developer|application developer|systems developer|game developer|"
    r"golang|rust|c\+\+|c#|dotnet|\.net|java developer|typescript|node\.?js|kubernetes|"
    r"applied scientist|research scientist|research engineer|ai engineer|ml engineer|graduate engineer|new grad|"
    r"devops|devsecops|platform engineer|infrastructure engineer|systems engineer|system engineer|system administrator|sysadmin|linux|kernel|"
    r"sre|site reliability|reliability engineer|performance engineer|cloud engineer|cloud developer|cloud infrastructure|cloudops|"
    r"security engineer|cybersecurity|cyber security|infosec|appsec|"
    r"qa automation|qa engineer|sdet|quality assurance engineer|test engineer|test automation|"
    r"automation engineer|workflow automation|rpa developer|rpa engineer|automation|"
    r"forward deployed|solutions engineer|solution engineer|technical support engineer|support engineer|customer reliability engineer|"
    r"embedded|rtos|firmware|qnx|autosar|automotive software|robotics engineer|gömülü|gomulu|"
    r"it specialist|it support|it engineer|it technician|it administrator|helpdesk|help desk|desktop support|"
    r"network engineer|network operations|network deployment|network security|data center|datacenter|"
    r"bt destek|bt uzman[ıi]|teknik destek|uygulama destek|veritaban[ıi]|veri taban[ıi]|"
    r"sistem yöneticisi|sistem yoneticisi|sistem mühendisi|sistem muhendisi|sistem uzman[ıi]|sistem destek|"
    r"bulut|siber güvenlik|siber guvenlik|bilgi güvenliği|bilgi guvenligi|"
    r"ağ mühendisi|ag muhendisi|ağ uzman[ıi]|ag uzman[ıi]|ağ ve sistem|ag ve sistem|"
    r"bilişim personeli|bilisim personeli|bilişim uzmanı|bilisim uzmani|bilişim|bilisim|bilgi teknolojileri|bilgi işlem|bilgi islem|"
    r"yapay zeka|makine öğrenmesi|makine ogrenmesi|derin öğrenme|derin ogrenme|"
    r"yazılım geliştirici|yazilim gelistirici|yazılım mühendisi|yazilim muhendisi|yazılım uzmanı|yazilim uzmani|yazilim|yazılım|"
    r"programcı|programci|veri bilimi|veri bilimci|veri mühendisi|veri muhendisi|veri analisti|geliştirici|gelistirici|otomasyon"
    r")\b"
    r"|(?:^|[\s(/,-])(?:\.net|c\+\+|c#)(?=[\s)/,-]|$)"
    r")",
    re.IGNORECASE,
)

US_ONLY_RE = re.compile(
    r"(us[- ]only|united states only|usa only|uk[- ]only|canada[- ]only|germany[- ]only|france[- ]only|must be located in the (u\.?s\.?|uk|united kingdom|canada)|authorized to work in the (us|u\.s\.|united states|uk|canada) without sponsorship|u\.s\. citizenship|us citizen|security clearance|ts/sci|within the united states|within the uk|only within the us|remote[,:\s\-]+(canada|united states|usa|us|brazil|india|australia|japan)\b)",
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

NON_US_ISO_COLLISION_RE = re.compile(
    r"\b(india|bengaluru|bangalore|hyderabad|mumbai|delhi|new delhi|pune|chennai|kolkata|noida|gurugram|gurgaon|"
    r"israel|tel aviv|jerusalem|haifa|colombia|bogota|bogotá|medellin|medellín|albania|tirana)\b",
    re.IGNORECASE,
)

US_DELAWARE_RE = re.compile(
    r",\s*DE(?:\s*,\s*(?:US|USA|United States))?\b"
)

US_COUNTRY_CODE_RE = re.compile(r"(?:^|[,\s(])US(?:[,\s)]|$)")


def _normalize_tr(text: str) -> str:
    """Normalize Turkish dotted capital I so Unicode case-insensitive regexes match reliably."""
    return text.replace("İ", "i").replace("\u0307", "")


def is_us_location(loc: str) -> bool:
    if not loc:
        return False
    if US_CITY_OR_COUNTRY_RE.search(loc) or US_COUNTRY_CODE_RE.search(loc):
        return True
    if US_STATE_CODE_RE.search(loc):
        # Avoid matching non-US ISO country codes like "Bengaluru, IN", "Tel Aviv, IL", "Bogota, CO", "Tirana, AL"
        if NON_US_ISO_COLLISION_RE.search(loc):
            return False
        return True
    if US_DELAWARE_RE.search(loc) and not GERMANY_OR_EU_DE_RE.search(loc):
        return True
    return False


# Explicit 5+ years candidate experience requirement (excludes lower-bound ranges like 2-4 / 3-5 years)
HIGH_EXP_RE = re.compile(
    r"(?:(?P<range_lo>\d+)\s*(?:[-–—]|to)\s*(?P<range_hi>\d+)\+?|(?P<single>\d+)\+?)\s*"
    r"(?:years?|yrs?)\s+(?:of\s+)?"
    r"(?:(?:relevant|hands[- ]?on|practical|commercial|proven|professional|industry|production|direct|recent|work)\s+){0,2}"
    r"(?:experience|software|engineering|ml|ai|python|backend|back-end|full[- ]?stack|development|data|cloud|devops|sre|it|building|working|in\b)",
    re.IGNORECASE,
)

COMPANY_BIO_BEFORE_RE = re.compile(
    r"\b(with\s+(?:over\s+|more\s+than\s+)?|for\s+(?:over\s+|more\s+than\s+)?|over\s+|more\s+than\s+|our\s+|company'?s\s+|founded|celebrating|backed\s+by|trusted\s+for|boasts?|brings?\s+together|heritage\s+of|track\s+record\s+of)\s*$",
    re.IGNORECASE,
)

CANDIDATE_REQ_BEFORE_RE = re.compile(
    r"\b(minimum(\s+of)?|at\s+least|require[ds]?|must\s+have|you\s+have|have|bring|possess|seeking|looking\s+for|qualifications?|requirements?)\b",
    re.IGNORECASE,
)

COMPANY_BIO_SENTENCE_RE = re.compile(
    r"\b(our company|we are a|we have been|founded in|headquartered|serving customers|helping (?:customers|clients|enterprises|businesses|organizations|companies)|industry leader|market leader|leading provider|global leader|pioneering|in business)\b",
    re.IGNORECASE,
)


def requires_high_experience(desc: str) -> bool:
    """Return True only when the description explicitly requires 5+ years of candidate experience.

    Ignores ranges starting below 5 years (e.g., '2-4 years', '3-5 years') and company bios
    (e.g., 'With 10 years of experience in AI, Acme builds...').
    """
    if not desc:
        return False
    for match in HIGH_EXP_RE.finditer(desc):
        range_lo = match.group("range_lo")
        single = match.group("single")
        min_years = int(range_lo) if range_lo is not None else int(single)
        if min_years < 5:
            continue

        # Extract the containing sentence/clause around the match to distinguish company bios from JD requirements
        start = match.start()
        end = match.end()
        sent_start = max(desc.rfind(".", 0, start), desc.rfind("\n", 0, start), desc.rfind("•", 0, start)) + 1
        next_stops = [pos for pos in (desc.find(".", end), desc.find("\n", end)) if pos != -1]
        sent_end = min(next_stops) if next_stops else len(desc)
        sentence = desc[sent_start:sent_end]
        prefix = desc[max(sent_start, start - 50) : start]

        if COMPANY_BIO_SENTENCE_RE.search(sentence) and not CANDIDATE_REQ_BEFORE_RE.search(prefix):
            continue
        if COMPANY_BIO_BEFORE_RE.search(prefix) and not CANDIDATE_REQ_BEFORE_RE.search(prefix):
            # e.g., "With 10 years of experience in AI, Acme Corp..."
            # If the clause explicitly introduces a company/bio rather than candidate qualifications, skip
            trailing = desc[end : min(sent_end, end + 80)]
            if re.search(r"^\s*(in\s+[\w\s/&+-]{1,40},|helping|delivering|serving|transforming|empowering|we\b|our\b)", trailing, re.IGNORECASE):
                continue
            if re.search(r"\b(for\s+(?:over\s+|more\s+than\s+)?|our\s+|company'?s\s+|founded|celebrating|backed\s+by|trusted\s+for)\s*$", prefix, re.IGNORECASE):
                continue
        return True
    return False


SINGLE_COUNTRY_NON_TR_RE = re.compile(
    r"^(remote[,\s\-]+)?(united kingdom|uk|poland|germany|france|spain|portugal|italy|netherlands|sweden|finland|norway|denmark|ireland|austria|switzerland|belgium|czechia|czech republic|romania|hungary|greece|berlin|munich|london|paris|amsterdam|warsaw|krakow|madrid|barcelona|dublin|stockholm|zurich|vienna|prague|helsinki|copenhagen|oslo|brussels)$",
    re.IGNORECASE,
)

VISA_RE = re.compile(
    r"(visa sponsor|relocation (support|assistance|package)|work permit|blue card|sponsoring visa)",
    re.IGNORECASE,
)

EMEA_GLOBAL_RE = re.compile(
    r"\b(worldwide|anywhere|global|emea|europe|eu|germany|deutschland|netherlands|uk|united kingdom|ireland|estonia|poland|spain|portugal|france|sweden|finland|norway|denmark|austria|switzerland|belgium|czech|czechia|romania|hungary|greece|italy|"
    r"berlin|munich|münchen|hamburg|frankfurt|amsterdam|rotterdam|london|dublin|tallinn|prague|stockholm|helsinki|copenhagen|oslo|warsaw|krakow|vienna|zurich|paris|madrid|barcelona|lisbon|porto|brussels|budapest|bucharest|milan)\b",
    re.IGNORECASE,
)

GENERIC_REMOTE_LOC_RE = re.compile(
    r"^(remote|fully remote|work from home|wfh|home[- ]?based|distributed|hybrid|anywhere|worldwide|global|emea|europe|eu)$",
    re.IGNORECASE,
)

REMOTE_SIGNAL_RE = re.compile(
    r"\b(remote|worldwide|anywhere|home[- ]?based|work from home|wfh|uzaktan|evden)\b",
    re.IGNORECASE,
)

TR_COUNTRY_RE = re.compile(r"\b(turkey|türkiye|turkiye)\b", re.IGNORECASE)
TR_TARGET_CITIES_RE = re.compile(
    r"\b("
    r"izmir|ankara|istanbul|eskisehir|eskişehir|aydin|aydın|mugla|muğla|milas|bodrum|denizli|manisa|antalya|"
    r"bursa|kocaeli|gebze|konya|kayseri|adana|gaziantep|samsun|sakarya|tekirdağ|tekirdag|"
    r"ataşehir|atasehir|levent|maslak|kadıköy|kadikoy|beşiktaş|besiktas|şişli|sisli|ümraniye|umraniye|"
    r"kağıthane|kagithane|sarıyer|sariyer|maltepe|kartal|pendik|tuzla|beykoz|bakırköy|bakirkoy|"
    r"çekmeköy|cekmekoy|çayırova|cayirova|çankaya|cankaya|odtü|odtu|itü|itu|teknopark|teknokent"
    r")\b",
    re.IGNORECASE,
)

JUNIOR_SIGNAL_RE = re.compile(
    r"\b(junior|jr\.?|entry[- ]?level|graduate|new grad|associate|trainee|early career|0-2|1-2|1-3|"
    r"yeni mezun|uzman yard[ıi]mc[ıi]s[ıi]|yeti[şs]tirilmek [üu]zere|yetenek program[ıi]|smart start)\b",
    re.IGNORECASE,
)

STACK_SIGNALS = [
    ("pytorch", 10),
    ("python", 10),
    ("scikit-learn", 6),
    ("xgboost", 6),
    ("lightgbm", 6),
    ("duckdb", 6),
    ("fastapi", 8),
    ("docker", 8),
    ("linux", 8),
    ("kubernetes", 5),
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
    ("embedded", 7),
    ("rtos", 6),
    ("qnx", 8),
    ("c++", 5),
    ("c#", 6),
    (".net", 6),
    ("rust", 5),
    ("golang", 4),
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
        "dropped_intern": 0,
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
        title_norm = _normalize_tr(title)
        loc_norm = _normalize_tr(loc)
        desc_norm = _normalize_tr(desc)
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

        # 2. Seniority, intern & non-tech hard exclusions
        if SENIOR_TITLE_RE.search(title_norm):
            stats["dropped_senior"] += 1
            continue
        if INTERN_TITLE_RE.search(title_norm):
            stats["dropped_intern"] += 1
            continue
        if NON_TECH_TITLE_RE.search(title_norm):
            stats["dropped_non_tech"] += 1
            continue
        if not ROLE_INCLUDE_RE.search(title_norm) and not (
            ROLE_INCLUDE_RE.search(desc_norm[:800]) and JUNIOR_SIGNAL_RE.search(title_norm)
        ):
            stats["dropped_irrelevant_role"] += 1
            continue

        # 3. US-only & 5+ years experience hard exclusions
        if US_ONLY_RE.search(loc) or US_ONLY_RE.search(desc):
            stats["dropped_us_only"] += 1
            continue
        if requires_high_experience(desc) and not JUNIOR_SIGNAL_RE.search(title_norm):
            stats["dropped_high_exp"] += 1
            continue

        # 4. Visa signal + 3-Tier geographic classification
        if VISA_RE.search(desc):
            job.visa_sponsorship = True

        loc_lower = loc_norm.lower()
        tags_lower = " ".join(job.tags).lower()
        is_eu_relocation = "eu-relocation" in tags_lower
        is_tr = bool(TR_COUNTRY_RE.search(loc_norm) or TR_TARGET_CITIES_RE.search(loc_norm))
        is_tr_city = bool(TR_TARGET_CITIES_RE.search(loc_norm))
        is_tr_country_only = bool(re.fullmatch(r"(turkey|türkiye|turkiye)", loc_norm.strip(), re.IGNORECASE))
        is_remote = job.is_remote or bool(REMOTE_SIGNAL_RE.search(loc_norm))
        job.is_remote = is_remote

        loc_is_generic = not loc_norm.strip() or bool(GENERIC_REMOTE_LOC_RE.match(loc_norm.strip()))

        if is_tr and is_remote:
            job.tier = "Katman 2 (TR Remote)"
        elif is_tr_city or is_tr_country_only:
            job.tier = "Katman 3 (TR Ofis/Hibrit)"
        elif is_us_location(loc) and "worldwide" not in loc_lower and "emea" not in loc_lower and "europe" not in loc_lower and "global" not in loc_lower:
            stats["dropped_us_only"] += 1
            continue
        elif (is_remote or job.visa_sponsorship or is_eu_relocation) and (
            EMEA_GLOBAL_RE.search(loc_norm)
            or (loc_is_generic and (is_remote or "emea" in tags_lower or "global" in tags_lower or "eu" in tags_lower))
        ):
            # Exclude single-country non-TR locations (e.g. "Remote, Poland" or "United Kingdom")
            # unless visa/relocation is offered or company is tagged eu-relocation
            if SINGLE_COUNTRY_NON_TR_RE.match(loc.strip()) and not (job.visa_sponsorship or is_eu_relocation):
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
