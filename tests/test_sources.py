from __future__ import annotations

import asyncio
import json
from datetime import timezone
from pathlib import Path
from unittest.mock import patch

from job_scout.models import JobPosting
from job_scout.sources import collect_all_async, parse_dt, parse_rss_xml, strip_html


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

    epoch_sec = parse_dt(1796648703)
    assert epoch_sec is not None and epoch_sec.tzinfo == timezone.utc

    epoch_ms = parse_dt(1796648703000)
    assert epoch_ms == epoch_sec

    rfc2822 = parse_dt("Wed, 18 Nov 2026 00:12:31 +0000")
    assert rfc2822 is not None and rfc2822.year == 2026 and rfc2822.month == 11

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
