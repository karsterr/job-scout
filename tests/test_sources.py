from __future__ import annotations

import asyncio
import json
from datetime import timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from job_scout.models import JobPosting
from job_scout.sources import (
    collect_all_async,
    fetch_jooble,
    fetch_smartrecruiters,
    parse_dt,
    parse_hn_hiring_items,
    parse_jooble_queries,
    parse_jooble_response,
    parse_personio_xml,
    parse_pinpoint_postings,
    parse_recruitee_offers,
    parse_rss_xml,
    parse_smartrecruiters_postings,
    parse_swissdevjobs_xml,
    parse_teamtailor_rss,
    strip_html,
)


def test_strip_html() -> None:
    raw = "<p>Hello &amp; <b>world</b>\n  Python   dev</p>"
    assert strip_html(raw) == "Hello & world Python dev"
    assert strip_html(None) == ""
    assert len(strip_html("a" * 200, max_len=50)) == 50


def test_parse_dt_formats() -> None:
    iso_z = parse_dt("2026-12-07T10:15:00Z")
    assert iso_z is not None and iso_z.tzinfo == timezone.utc and iso_z.year == 2026

    naive_iso = parse_dt("2026-12-07T10:15:00")
    assert naive_iso is not None and naive_iso.tzinfo == timezone.utc

    utc_space = parse_dt("2026-11-27 12:13:36 UTC")
    assert utc_space is not None and utc_space.tzinfo == timezone.utc and utc_space.month == 11 and utc_space.day == 27

    epoch_sec = parse_dt(1796648703)
    assert epoch_sec is not None and epoch_sec.tzinfo == timezone.utc

    epoch_ms = parse_dt(1796648703000)
    assert epoch_ms == epoch_sec

    rfc2822 = parse_dt("Wed, 18 Nov 2026 00:12:31 +0000")
    assert rfc2822 is not None and rfc2822.year == 2026 and rfc2822.month == 11

    dot_date = parse_dt("27.11.2026")
    assert dot_date is not None and dot_date.year == 2026 and dot_date.month == 11 and dot_date.day == 27

    assert parse_dt("") is None
    assert parse_dt(None) is None
    assert parse_dt("not-a-date") is None


def test_parse_rss_xml_wwr_and_atom() -> None:
    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel>
      <item>
        <title>AcmeLabs: Junior Python Engineer</title>
        <region>Anywhere in the World</region>
        <category>Back-End Programming</category>
        <description>&lt;p&gt;Build FastAPI APIs&lt;/p&gt;</description>
        <pubDate>Wed, 18 Nov 2026 00:12:31 +0000</pubDate>
        <guid>https://weworkremotely.com/remote-jobs/acmelabs-junior-python</guid>
        <link>https://weworkremotely.com/remote-jobs/acmelabs-junior-python</link>
      </item>
    </channel></rss>
    """
    jobs = parse_rss_xml(
        rss_xml,
        {
            "name": "WWR",
            "slug": "wwr-programming",
            "region": "global-remote",
            "default_location": "Worldwide",
            "is_remote": True,
            "split_title_company": True,
        },
    )
    assert len(jobs) == 1
    assert jobs[0].company == "AcmeLabs"
    assert jobs[0].title == "Junior Python Engineer"
    assert jobs[0].location == "Anywhere in the World"
    assert jobs[0].published_at is not None
    assert jobs[0].source == "rss:wwr-programming"

    atom_xml = """<?xml version="1.0" encoding="utf-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <title>Bilişim Personeli Alımı</title>
        <id>tag:gov,2026:123</id>
        <link href="https://example.gov.tr/ilan/123"/>
        <updated>2026-12-07T08:00:00Z</updated>
        <summary>Python ve Linux bilen personel.</summary>
      </entry>
    </feed>
    """
    atom_jobs = parse_rss_xml(atom_xml, {"name": "Kamu", "slug": "kamu", "default_location": "Turkey"})
    assert len(atom_jobs) == 1
    assert atom_jobs[0].title == "Bilişim Personeli Alımı"
    assert atom_jobs[0].url == "https://example.gov.tr/ilan/123"

    assert parse_rss_xml("<broken", {"slug": "bad"}) == []


def test_parse_rss_xml_separator_and_prefix_location() -> None:
    bsj_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel>
      <item>
        <title>Applied ML Engineer // Laniakea Solutions</title>
        <link>https://berlinstartupjobs.com/engineering/applied-ml/</link>
        <description>&lt;p&gt;Time series PyTorch&lt;/p&gt;</description>
        <pubDate>Tue, 08 Dec 2026 16:14:11 +0000</pubDate>
      </item>
    </channel></rss>
    """
    bsj_jobs = parse_rss_xml(
        bsj_xml,
        {
            "name": "BSJ",
            "slug": "berlinstartupjobs-eng",
            "region": "eu-relocation",
            "default_location": "Berlin, Germany",
            "title_company_separator": " // ",
            "company_after_separator": True,
        },
    )
    assert len(bsj_jobs) == 1
    assert bsj_jobs[0].title == "Applied ML Engineer"
    assert bsj_jobs[0].company == "Laniakea Solutions"
    assert bsj_jobs[0].location == "Berlin, Germany"

    pyorg_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel>
      <item>
        <title>Backend Engineer, Data Pipelines, Adanos Software GmbH</title>
        <link>https://www.python.org/jobs/999/</link>
        <description>Berlin, Germany &lt;p&gt;Python FastAPI pipelines&lt;/p&gt;</description>
      </item>
    </channel></rss>
    """
    py_jobs = parse_rss_xml(
        pyorg_xml,
        {
            "name": "Python.org",
            "slug": "python-org",
            "default_location": "",
            "title_company_separator": ", ",
            "company_after_separator": True,
            "extract_prefix_location": True,
        },
    )
    assert len(py_jobs) == 1
    assert py_jobs[0].title == "Backend Engineer, Data Pipelines"
    assert py_jobs[0].company == "Adanos Software GmbH"
    assert py_jobs[0].location == "Berlin, Germany"


def test_parse_smartrecruiters_postings_and_country_dedup() -> None:
    payload = {
        "totalFound": 2,
        "content": [
            {
                "id": "7440001001",
                "name": "Junior Python Engineer",
                "company": {"identifier": "BoschGroup", "name": "Bosch Group"},
                "releasedDate": "2026-12-09T09:30:00.000Z",
                "location": {
                    "city": "Istanbul",
                    "country": "tr",
                    "remote": True,
                    "hybrid": False,
                    "fullLocation": "Istanbul, Turkey",
                },
                "department": {"label": "Engineering"},
                "function": {"label": "Software Development"},
                "experienceLevel": {"label": "Entry Level"},
                "typeOfEmployment": {"label": "Full-time"},
            },
            {
                "id": "7440001002",
                "name": "Linux Systems Engineer",
                "company": {"identifier": "BoschGroup", "name": "Bosch Group"},
                "releasedDate": "2026-12-08T12:00:00Z",
                "location": {"city": "Berlin", "region": "BE", "country": "de", "remote": False, "hybrid": True},
                "postingUrl": "https://jobs.smartrecruiters.com/BoschGroup/custom-link",
            },
        ],
    }
    company = {"name": "Bosch", "slug": "BoschGroup", "region": "eu-relocation", "countries": ["tr"]}
    jobs = parse_smartrecruiters_postings(payload, company)
    assert len(jobs) == 2
    assert jobs[0].source == "smartrecruiters"
    assert jobs[0].external_id == "7440001001"
    assert jobs[0].url == "https://jobs.smartrecruiters.com/BoschGroup/7440001001"
    assert jobs[0].is_remote is True
    assert "Istanbul, Turkey" in jobs[0].location
    assert "Entry Level" in jobs[0].description
    assert jobs[1].url == "https://jobs.smartrecruiters.com/BoschGroup/custom-link"
    assert jobs[1].location == "Berlin, BE, DE"

    # Verify fetch_smartrecruiters queries default + extra countries and deduplicates overlapping IDs
    calls = []

    async def fake_get(url, params=None):
        calls.append((url, dict(params or {})))
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = payload
        return resp

    fake_client = MagicMock(spec=httpx.AsyncClient)
    fake_client.get = AsyncMock(side_effect=fake_get)
    fetched = asyncio.run(fetch_smartrecruiters(fake_client, company))
    assert len(calls) == 2
    assert calls[0][1] == {"limit": 100}
    assert calls[1][1] == {"limit": 100, "country": "tr"}
    assert len(fetched) == 2


def test_parse_teamtailor_rss() -> None:
    xml_text = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:tt="https://teamtailor.com/locations">
      <channel>
        <title>OPLOG</title>
        <item>
          <title>Junior Python Backend Engineer</title>
          <description>&lt;p&gt;Build FastAPI robotics APIs&lt;/p&gt;</description>
          <pubDate>Tue, 08 Dec 2026 18:18:37 +0300</pubDate>
          <link>https://careers.oplog.io/jobs/123-python-backend</link>
          <remoteStatus>fully</remoteStatus>
          <guid>dd849704-92b0-48ed-8b17-79b455400ebc</guid>
          <tt:locations>
            <tt:location>
              <tt:city>Istanbul</tt:city>
              <tt:country>Turkiye</tt:country>
            </tt:location>
          </tt:locations>
          <tt:department>Engineering</tt:department>
          <tt:role>Backend</tt:role>
        </item>
      </channel>
    </rss>
    """
    jobs = parse_teamtailor_rss(xml_text, {"name": "OPLOG", "slug": "oplog", "region": "tr"})
    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "teamtailor"
    assert job.company == "OPLOG"
    assert job.title == "Junior Python Backend Engineer"
    assert job.is_remote is True
    assert job.location == "Remote (Istanbul, Turkiye)"
    assert job.url == "https://careers.oplog.io/jobs/123-python-backend"
    assert "FastAPI robotics" in job.description
    assert "Engineering" in job.tags
    assert job.published_at is not None

    assert parse_teamtailor_rss("<broken", {"name": "Bad", "slug": "bad"}) == []


def test_parse_recruitee_offers() -> None:
    payload = {
        "offers": [
            {
                "id": 2843225,
                "slug": "artificial-intelligence-engineer-1",
                "status": "published",
                "title": "Artificial Intelligence Engineer",
                "city": "Istanbul",
                "country": "Türkiye",
                "location": "Remote job",
                "remote": True,
                "department": "Technology",
                "experience_code": "mid_level",
                "published_at": "2026-12-05 12:13:36 UTC",
                "careers_url": "https://careers.obilet.com/o/artificial-intelligence-engineer-1",
                "description": "<p>Build LLM agents</p>",
                "requirements": "<ul><li>Python and RAG pipelines</li></ul>",
                "tags": ["python", "llm"],
            },
            {
                "id": 9999999,
                "status": "draft",
                "title": "Unpublished Draft Role",
            },
        ]
    }
    jobs = parse_recruitee_offers(payload, {"name": "Obilet", "slug": "obilet", "region": "tr"})
    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "recruitee"
    assert job.external_id == "2843225"
    assert job.company == "Obilet"
    assert job.is_remote is True
    assert job.location == "Remote (Istanbul, Türkiye)"
    assert job.published_at is not None and job.published_at.day == 5
    assert "Build LLM agents" in job.description
    assert "RAG pipelines" in job.description
    assert job.url == "https://careers.obilet.com/o/artificial-intelligence-engineer-1"


def test_jooble_query_and_api_parsing() -> None:
    queries = parse_jooble_queries(["AI ML Python@Turkey", "Linux Remote"])
    assert queries == [("AI ML Python", "Turkey"), ("Linux Remote", "")]

    sample_resp = {
        "totalCount": 1,
        "jobs": [
            {
                "id": 55112233,
                "title": "Junior Machine Learning Engineer",
                "company": "Anatolia AI",
                "location": "Ankara, Turkey",
                "snippet": "Work on <b>PyTorch</b> and FastAPI services.",
                "source": "kariyer.net",
                "type": "Full-time",
                "link": "https://tr.jooble.org/desc/55112233",
                "updated": "2026-12-09T11:20:00.0000000",
            }
        ],
    }
    parsed = parse_jooble_response(sample_resp, query_location="Turkey")
    assert len(parsed) == 1
    assert parsed[0].source == "jooble"
    assert parsed[0].external_id == "55112233"
    assert parsed[0].company == "Anatolia AI"
    assert parsed[0].location == "Ankara, Turkey"
    assert "PyTorch" in parsed[0].description

    # Empty key skips cleanly without HTTP calls
    fake_client = MagicMock(spec=httpx.AsyncClient)
    fake_client.post = AsyncMock()
    assert asyncio.run(fetch_jooble(fake_client, "", ["AI@Turkey"])) == []
    fake_client.post.assert_not_called()

    # Valid key sends POST with expected payload and deduplicates across queries
    resp_mock = MagicMock()
    resp_mock.status_code = 200
    resp_mock.json.return_value = sample_resp
    fake_client.post = AsyncMock(return_value=resp_mock)

    fetched = asyncio.run(fetch_jooble(fake_client, "secret-key", ["AI ML@Turkey", "Python@Turkey"]))
    assert fake_client.post.call_count == 2
    first_call = fake_client.post.call_args_list[0]
    assert first_call.args[0] == "https://jooble.org/api/secret-key"
    assert first_call.kwargs["json"] == {"keywords": "AI ML", "page": "1", "location": "Turkey"}
    assert len(fetched) == 1  # deduplicated by external_id


def test_collect_all_async_isolates_failing_source(tmp_path: Path) -> None:
    cfg = {
        "greenhouse": [
            {"name": "GoodCo", "slug": "goodco", "region": "global-remote"},
            {"name": "BadCo", "slug": "badco", "region": "global-remote"},
        ],
        "feeds": {"arbeitnow": False, "remotive": False, "remoteok": False, "jobicy": False, "himalayas": False},
        "rss_feeds": [],
    }
    cfg_path = tmp_path / "companies.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

    good_job = JobPosting(
        source="greenhouse",
        external_id="1",
        company="GoodCo",
        title="Junior Python Engineer",
        location="Remote",
        url="https://example.com/1",
        description="Python",
    )

    async def fake_gh(client, company):
        if company["slug"] == "badco":
            raise RuntimeError("boom")
        return [good_job]

    with patch("job_scout.sources.fetch_greenhouse", side_effect=fake_gh):
        result = asyncio.run(collect_all_async(cfg_path, max_concurrency=4))

    assert len(result) == 1
    assert result[0].company == "GoodCo"


def test_parse_personio_xml() -> None:
    xml_text = """<?xml version="1.0" encoding="UTF-8"?>
    <workzag-jobs>
      <position>
        <id>2628992</id>
        <office>Berlin</office>
        <additionalOffices><office>Munich</office></additionalOffices>
        <department>Automotive Linux</department>
        <name>Junior Embedded Linux Engineer (QNX/C++)</name>
        <employmentType>permanent</employmentType>
        <seniority>entry-level</seniority>
        <createdAt>2026-12-08T10:00:00+00:00</createdAt>
        <applyUrl>https://mbition.jobs.personio.de/job/2628992</applyUrl>
        <jobDescriptions>
          <jobDescription>
            <name>Your Role</name>
            <value>&lt;p&gt;Build QNX and Linux kernel services in C++ and Python.&lt;/p&gt;</value>
          </jobDescription>
        </jobDescriptions>
      </position>
    </workzag-jobs>
    """
    jobs = parse_personio_xml(xml_text, {"name": "MBition", "slug": "mbition", "tld": "de", "region": "eu-relocation"})
    assert len(jobs) == 1
    assert jobs[0].source == "personio"
    assert jobs[0].external_id == "2628992"
    assert jobs[0].location == "Berlin / Munich"
    assert "QNX and Linux kernel" in jobs[0].description
    assert jobs[0].url == "https://mbition.jobs.personio.de/job/2628992"
    assert parse_personio_xml("<broken", {"name": "Bad", "slug": "bad"}) == []


def test_parse_pinpoint_postings() -> None:
    payload = {
        "data": [
            {
                "id": 147519,
                "title": "Junior Python Backend Engineer",
                "url": "https://seon.pinpointhq.com/en/postings/abc-123",
                "workplace_type": "remote",
                "employment_type_text": "Full Time",
                "location": {"city": "Budapest", "country": "Hungary", "name": "Budapest"},
                "job": {"department": {"name": "Engineering"}},
                "description": "<p>Build fraud detection APIs in Python.</p>",
                "skills_knowledge_expertise": "<p>FastAPI, Docker, Linux</p>",
            }
        ]
    }
    jobs = parse_pinpoint_postings(payload, {"name": "SEON", "slug": "seon", "region": "eu-remote"})
    assert len(jobs) == 1
    assert jobs[0].source == "pinpoint"
    assert jobs[0].external_id == "147519"
    assert jobs[0].is_remote is True
    assert "Budapest, Hungary" in jobs[0].location
    assert "FastAPI, Docker, Linux" in jobs[0].description


def test_parse_swissdevjobs_xml_and_hn_whoishiring() -> None:
    sdj_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <jobs>
      <job id="ch-101">
        <title>Junior Python &amp; ML Engineer</title>
        <company>Alpine AI AG</company>
        <city>Zurich</city>
        <country>Switzerland</country>
        <url>https://swissdevjobs.ch/jobs/alpine-ai-junior-ml</url>
        <pubdate>05.12.2026</pubdate>
        <salary>CHF 95'000 - 110'000</salary>
        <description>&lt;p&gt;We offer visa sponsorship and relocation support.&lt;/p&gt;</description>
      </job>
    </jobs>
    """
    sdj_jobs = parse_swissdevjobs_xml(sdj_xml)
    assert len(sdj_jobs) == 1
    assert sdj_jobs[0].source == "swissdevjobs"
    assert sdj_jobs[0].visa_sponsorship is True
    assert sdj_jobs[0].published_at is not None and sdj_jobs[0].published_at.day == 5

    hn_payload = {
        "id": 50716606,
        "children": [
            {
                "id": 50716636,
                "created_at": "2026-12-01T16:02:53.000Z",
                "text": "Acme AI | Junior Python &amp; Linux Engineer | REMOTE (Worldwide / EMEA) | Full-time<p>Build open-source ML tooling with PyTorch and Docker. Visa sponsorship available.</p>",
            },
            {
                "id": 50716699,
                "created_at": "2026-12-01T16:05:00.000Z",
                "text": "Just a general discussion comment with no pipe header.",
            },
        ],
    }
    hn_jobs = parse_hn_hiring_items(hn_payload)
    assert len(hn_jobs) == 1
    assert hn_jobs[0].source == "hn:whoishiring"
    assert hn_jobs[0].company == "Acme AI"
    assert "Junior Python & Linux Engineer" in hn_jobs[0].title
    assert hn_jobs[0].is_remote is True
    assert hn_jobs[0].visa_sponsorship is True
    assert hn_jobs[0].url == "https://news.ycombinator.com/item?id=50716636"


def test_companies_json_integrity() -> None:
    cfg_path = Path(__file__).resolve().parents[1] / "companies.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))

    providers = (
        "greenhouse",
        "lever",
        "ashby",
        "workable",
        "smartrecruiters",
        "teamtailor",
        "recruitee",
        "personio",
        "pinpoint",
    )
    total_ats = 0
    for prov in providers:
        entries = cfg.get(prov, [])
        assert isinstance(entries, list), f"{prov} must be a list"
        assert len(entries) >= 1, f"{prov} should contain at least one company"
        seen_slugs: set[str] = set()
        for entry in entries:
            name = str(entry.get("name") or "").strip()
            slug = str(entry.get("slug") or "").strip()
            region = str(entry.get("region") or "").strip()
            assert name, f"Missing name in {prov}: {entry}"
            assert slug, f"Missing slug in {prov}: {entry}"
            assert region, f"Missing region in {prov}: {entry}"
            assert slug.lower() not in seen_slugs, f"Duplicate slug {slug} in {prov}"
            seen_slugs.add(slug.lower())
        total_ats += len(entries)

    assert total_ats >= 200
    assert isinstance(cfg.get("feeds"), dict)

    seen_rss: set[str] = set()
    for feed in cfg.get("rss_feeds", []):
        slug = str(feed.get("slug") or "").strip()
        url = str(feed.get("url") or "").strip()
        assert slug and slug not in seen_rss, f"Invalid or duplicate rss slug: {slug}"
        assert url.startswith(("http://", "https://")), f"Invalid RSS URL for {slug}: {url}"
        seen_rss.add(slug)
