from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from job_scout.filters import (
    classify_and_filter,
    is_us_location,
    requires_high_experience,
)
from job_scout.models import JobPosting


def _job(**overrides) -> JobPosting:
    base = dict(
        source="greenhouse",
        external_id="1",
        company="TestCo",
        title="Junior Python Engineer",
        location="Remote, EMEA",
        url="https://example.com/1",
        description="Python FastAPI Docker role for early career engineers.",
        published_at=datetime.now(timezone.utc) - timedelta(hours=6),
        is_remote=True,
        visa_sponsorship=False,
        tags=["emea-remote"],
    )
    base.update(overrides)
    return JobPosting(**base)


def test_non_us_iso_codes_not_flagged_as_us() -> None:
    assert not is_us_location("Berlin, DE")
    assert not is_us_location("Munich, DE")
    assert not is_us_location("Remote, DE")
    assert not is_us_location("Frankfurt, Germany")
    assert not is_us_location("Remote, or hybrid (EU)")
    assert not is_us_location("Bengaluru, IN")
    assert not is_us_location("Hyderabad, IN")
    assert not is_us_location("Tel Aviv, IL")
    assert not is_us_location("Bogota, CO")
    assert not is_us_location("Tirana, AL")


def test_us_locations_still_detected() -> None:
    assert is_us_location("Austin, TX")
    assert is_us_location("San Francisco, CA")
    assert is_us_location("Wilmington, DE")
    assert is_us_location("Wilmington, DE, USA")
    assert is_us_location("Remote, NY")
    assert is_us_location("Chicago, IL")
    assert is_us_location("Raleigh, US, North Carolina")


def test_non_emea_concrete_locations_not_overridden_by_global_or_eu_tags() -> None:
    argentina = _job(
        external_id="arg-1",
        source="jobicy",
        company="Newsweek",
        title="AI Engineer",
        location="Argentina",
        is_remote=True,
        tags=["global-remote"],
    )
    india_onsite = _job(
        external_id="in-1",
        company="Celonis",
        title="Full stack AI Engineer",
        location="Bangalore, India",
        is_remote=False,
        tags=["eu-relocation"],
    )
    raleigh_us = _job(
        external_id="us-nc",
        company="Celonis",
        title="Associate AI Engineer",
        location="Raleigh, US, North Carolina",
        is_remote=False,
        tags=["eu-relocation"],
    )
    marketer = _job(
        external_id="mkt-1",
        company="EverAI",
        title="Junior Performance Marketer",
        location="Europe",
        is_remote=True,
        tags=["emea-remote"],
    )

    kept, stats = classify_and_filter([argentina, india_onsite, raleigh_us, marketer], max_age_days=21)
    assert kept == []
    assert stats["dropped_region"] == 2
    assert stats["dropped_us_only"] == 1
    assert stats["dropped_non_tech"] == 1


def test_classify_keeps_berlin_de_with_visa() -> None:
    job = _job(
        source="arbeitnow",
        company="AcmeAI",
        title="Junior AI Engineer",
        location="Berlin, DE",
        description="Python PyTorch role with visa sponsorship and relocation package.",
        tags=[],
    )
    kept, stats = classify_and_filter([job], max_age_days=21)
    assert stats["dropped_us_only"] == 0
    assert len(kept) == 1
    assert kept[0].tier == "Katman 1 (Global/EU Remote & Visa)"


def test_eu_relocation_company_passes_single_country_and_onsite_eu() -> None:
    jetbrains = _job(
        external_id="jb-1",
        company="JetBrains",
        title="Software Engineer (Python)",
        location="Munich",
        is_remote=False,
        description="Build developer tools with Python and Linux.",
        tags=["eu-relocation"],
    )
    wise = _job(
        external_id="wise-1",
        company="Wise",
        title="Data Engineer",
        location="Remote, United Kingdom",
        is_remote=True,
        description="Work on scalable data pipelines in SQL and Python.",
        tags=["eu-relocation"],
    )
    # Non-relocation company with single-country EU location and no visa mention should still drop
    local_only = _job(
        external_id="pl-1",
        company="LocalCo",
        title="Python Engineer",
        location="Remote, Poland",
        is_remote=True,
        description="Build backend services in Python.",
        tags=["emea-remote"],
    )
    # US location for eu-relocation company must still be dropped
    us_office = _job(
        external_id="jb-us",
        company="JetBrains",
        title="Python Engineer",
        location="Austin, TX",
        is_remote=False,
        description="Build tools in Python.",
        tags=["eu-relocation"],
    )

    kept, stats = classify_and_filter([jetbrains, wise, local_only, us_office], max_age_days=21)
    kept_ids = {j.external_id for j in kept}
    assert kept_ids == {"jb-1", "wise-1"}
    assert stats["dropped_region"] == 1
    assert stats["dropped_us_only"] == 1


def test_requires_high_experience_ignores_company_bios_and_junior_ranges() -> None:
    assert not requires_high_experience("With 10 years of experience in AI, Acme Corp builds modern software.")
    assert not requires_high_experience("For over 15 years of industry experience serving enterprises worldwide.")
    assert not requires_high_experience("Our company brings 12 years of experience helping clients scale.")
    assert not requires_high_experience("We look for 2-4 years of experience in Python and Docker.")
    assert not requires_high_experience("3-5 years of software engineering experience preferred.")
    assert not requires_high_experience("4 years of backend experience with PostgreSQL.")


def test_requires_high_experience_drops_explicit_5_plus_reqs() -> None:
    assert requires_high_experience("Minimum 5 years of software engineering experience required.")
    assert requires_high_experience("At least 6 years of experience with Python and distributed systems.")
    assert requires_high_experience("5+ years of professional ML experience.")
    assert requires_high_experience("5-8 years of backend development experience.")


def test_junior_title_overrides_high_exp_in_description() -> None:
    junior_job = _job(
        external_id="jr-1",
        title="Junior Software Engineer",
        description="Team has 5+ years of production ML experience. Great for new grads.",
    )
    mid_job = _job(
        external_id="mid-1",
        title="Software Engineer",
        description="Requirements: 6+ years of professional software engineering experience.",
    )
    kept, stats = classify_and_filter([junior_job, mid_job], max_age_days=21)
    assert [j.external_id for j in kept] == ["jr-1"]
    assert stats["dropped_high_exp"] == 1


@pytest.mark.parametrize(
    "title",
    [
        "Sözleşmeli Bilişim Personeli",
        "BİLİŞİM UZMANI",
        "BT Destek Uzmanı",
        "Sistem ve Ağ Mühendisi",
        "IT Support Specialist",
        "Programcı",
        "Yazılım Geliştirici",
        "Veri Analisti",
        "Automation Engineer",
        "Analytics Engineer",
        "Site Reliability Engineer",
        "Cloud Engineer",
        "QA Automation Engineer",
        "Forward Deployed Engineer",
        "Embedded RTOS Engineer",
        "Artificial Intelligence Engineer",
        "Automotive Software Engineer (QNX)",
        ".NET Backend Developer",
        "C++ Robotics Engineer",
        "Technical Support Engineer",
        "Security Engineer",
        "Performance Engineer, Kernel and Memory",
        "Siber Güvenlik Uzmanı",
        "Gömülü Sistem Mühendisi",
    ],
)
def test_expanded_role_inclusion_titles(title: str) -> None:
    job = _job(external_id=title, title=title, location="Ankara, Turkey", is_remote=False, tags=["tr"])
    kept, stats = classify_and_filter([job], max_age_days=21)
    assert len(kept) == 1, f"Expected title {title!r} to be kept, stats={stats}"


@pytest.mark.parametrize(
    "city",
    [
        "Bursa",
        "Kocaeli",
        "Gebze",
        "Konya",
        "Kayseri",
        "Adana",
        "Gaziantep",
        "Samsun",
        "Sakarya",
        "Tekirdağ",
        "Tekirdag",
        "İZMİR",
        "İSTANBUL",
        "Eskişehir",
    ],
)
def test_expanded_tr_target_cities(city: str) -> None:
    job = _job(
        external_id=city,
        title="Yazılım Geliştirici",
        location=f"{city}, Turkey",
        is_remote=False,
        tags=["tr"],
    )
    kept, _ = classify_and_filter([job], max_age_days=21)
    assert len(kept) == 1
    assert kept[0].tier == "Katman 3 (TR Ofis/Hibrit)"


def test_tr_non_target_city_dropped_and_tr_remote_tier2() -> None:
    non_target = _job(
        external_id="tr-non-target",
        title="Python Developer",
        location="Trabzon, Turkey",
        is_remote=False,
        tags=["tr"],
    )
    tr_remote = _job(
        external_id="tr-remote",
        title="Python Developer",
        location="Remote, Turkey",
        is_remote=True,
        tags=["tr"],
    )
    kept, stats = classify_and_filter([non_target, tr_remote], max_age_days=21)
    assert [j.external_id for j in kept] == ["tr-remote"]
    assert kept[0].tier == "Katman 2 (TR Remote)"
    assert stats["dropped_region"] == 1


def test_dedup_and_freshness_filtering() -> None:
    now = datetime.now(timezone.utc)
    fresh = _job(external_id="a", company="Acme", title="Python Engineer", published_at=now - timedelta(hours=4))
    dup = _job(external_id="b", company="acme ", title="python engineer", published_at=now - timedelta(hours=2))
    stale = _job(external_id="c", company="OldCo", title="Python Engineer", published_at=now - timedelta(days=30))

    kept, stats = classify_and_filter([fresh, dup, stale], max_age_days=21)
    assert [j.external_id for j in kept] == ["a"]
    assert kept[0].freshness_tag == "<24h"
    assert stats["dropped_old"] == 1


@pytest.mark.parametrize(
    "title",
    [
        "Intern Demo Experience & Applied AI",
        "Applied Science Intern",
        "Software Engineering Internship (Summer 2027)",
        "Working Student - AI Engineering",
        "Werkstudent Python Backend (m/w/d)",
        "Praktikum Machine Learning",
        "Software Developer Co-op",
        "Yazılım Mühendisliği Stajyeri",
        "Bilişim Staj Programı",
        "İNTERN AI Engineer",
    ],
)
def test_intern_and_student_titles_are_hard_dropped(title: str) -> None:
    job = _job(external_id=title, title=title, location="Madrid, Spain", is_remote=False, tags=["eu-relocation"])
    kept, stats = classify_and_filter([job], max_age_days=21)
    assert kept == []
    assert stats["dropped_intern"] == 1


@pytest.mark.parametrize(
    "title",
    [
        "Internal Tools Software Engineer",
        "International AI Platform Engineer",
        "Associate Applied (AI) Value Engineer",
        "Graduate Software Engineer",
        "Software Engineer I (Backend)",
    ],
)
def test_non_intern_similar_words_are_not_false_positives(title: str) -> None:
    job = _job(external_id=title, title=title, location="Remote, EMEA", is_remote=True, tags=["emea-remote"])
    kept, stats = classify_and_filter([job], max_age_days=21)
    assert len(kept) == 1


def test_home_based_emea_tr_districts_and_early_career_tracks() -> None:
    canonical_job = _job(
        external_id="canonical-1",
        title="Linux Software Engineer - Ubuntu",
        location="Home Based - Americas; Home Based - EMEA",
        is_remote=False,
        tags=["global-remote"],
    )
    tr_district_job = _job(
        external_id="tr-district-1",
        title="Yazılım Geliştirici",
        location="Ataşehir, Türkiye",
        is_remote=False,
        tags=["tr"],
    )
    tr_trainee_job = _job(
        external_id="tr-trainee-1",
        title="Uzman Yardımcısı (Yetiştirilmek Üzere)",
        location="Teknopark, Ankara",
        description="Python, Linux, Docker ve SQL ile backend geliştirme.",
        is_remote=False,
        tags=["tr"],
    )

    kept, stats = classify_and_filter([canonical_job, tr_district_job, tr_trainee_job], max_age_days=21)
    assert len(kept) == 3, f"Expected all 3 kept, stats={stats}"
    tiers = {j.external_id: j.tier for j in kept}
    assert tiers["canonical-1"] == "Katman 1 (Global/EU Remote & Visa)"
    assert tiers["tr-district-1"] == "Katman 3 (TR Ofis/Hibrit)"
    assert tiers["tr-trainee-1"] == "Katman 3 (TR Ofis/Hibrit)"
    assert stats["dropped_intern"] == 0
