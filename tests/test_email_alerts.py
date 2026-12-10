from __future__ import annotations

from email.message import EmailMessage
from pathlib import Path
from unittest.mock import MagicMock, patch

from job_scout.config import Settings
from job_scout.email_alerts import (
    fetch_email_alert_jobs,
    identify_alert_source,
    parse_alert_email_bytes,
    parse_alert_email_message,
)
from job_scout.filters import classify_and_filter


def _build_email(
    *,
    sender: str,
    subject: str,
    html_body: str | None = None,
    text_body: str | None = None,
    date_header: str = "Thu, 10 Dec 2026 08:30:00 +0000",
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "candidate@example.com"
    msg["Subject"] = subject
    msg["Date"] = date_header
    if text_body is not None and html_body is not None:
        msg.set_content(text_body)
        msg.add_alternative(html_body, subtype="html")
    elif html_body is not None:
        msg.set_content(html_body, subtype="html")
    else:
        msg.set_content(text_body or "")
    return msg


def _make_settings(tmp_path: Path, **overrides) -> Settings:
    base = dict(
        base_dir=tmp_path,
        companies_path=tmp_path / "companies.json",
        profile_path=tmp_path / "profile.md",
        db_path=tmp_path / "job_scout.db",
        reports_dir=tmp_path / "reports",
        gemini_api_key="",
        gemini_model="gemini-3.5-flash-lite",
        ntfy_url="",
        uptime_kuma_push_url="",
        sheets_webhook_url="",
        sheets_webhook_token="",
        max_job_age_days=21,
        min_notify_score=65,
        min_sheets_score=45,
        max_ai_score_per_run=35,
        ai_batch_size=5,
        smtp_host="smtp.gmail.com",
        smtp_port=587,
        smtp_user="",
        smtp_app_password="",
        digest_to_email="",
    )
    base.update(overrides)
    return Settings(**base)


def test_identify_alert_source() -> None:
    assert identify_alert_source("LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>", "New Python jobs") == "email:linkedin"
    assert identify_alert_source("LinkedIn <messages-noreply@linkedin.com>", "You have a new connection") is None
    assert identify_alert_source("Kariyer.net <ilan@kariyer.net>", "Sana özel ilanlar") == "email:kariyernet"
    assert identify_alert_source("Indeed <alert@indeed.com>", "5 new Python jobs") == "email:indeed"
    assert identify_alert_source("Jooble <alerts@tr.jooble.org>", "Yeni yazılım ilanları") == "email:jooble"
    assert identify_alert_source("İŞKUR <bilgilendirme@iskur.gov.tr>", "Açık İş İlanları") == "email:iskur"
    assert identify_alert_source("Newsletter <news@example.com>", "Weekly digest") is None


def test_parse_linkedin_html_alert() -> None:
    html_body = """
    <html><body>
      <table>
        <tr><td>
          <a href="https://www.linkedin.com/comm/jobs/view/4123456789/?trackingId=abc&amp;trk=eml">Junior AI Engineer</a>
          <p>Anatolia Labs · Istanbul, Türkiye (Remote)</p>
          <p>PyTorch, Python, FastAPI</p>
        </td></tr>
        <tr><td>
          <a href="https://www.linkedin.com/jobs/view/4123456790?refId=xyz">Linux Systems Engineer</a>
          <p>CloudTR</p>
          <p>Ankara, Turkey</p>
        </td></tr>
        <tr><td>
          <a href="https://www.linkedin.com/comm/jobs/view/4123456789/?trk=duplicate">Apply now</a>
          <a href="https://www.linkedin.com/jobs/search/?keywords=python">See all jobs</a>
          <a href="https://www.linkedin.com/psettings/email">Unsubscribe</a>
        </td></tr>
      </table>
    </body></html>
    """
    msg = _build_email(
        sender="LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>",
        subject="Your job alert for Junior Python AI in Turkey",
        html_body=html_body,
    )
    jobs = parse_alert_email_message(msg)
    assert len(jobs) == 2

    assert jobs[0].source == "email:linkedin"
    assert jobs[0].external_id == "4123456789"
    assert jobs[0].url == "https://www.linkedin.com/jobs/view/4123456789/"
    assert jobs[0].title == "Junior AI Engineer"
    assert jobs[0].company == "Anatolia Labs"
    assert "Istanbul" in jobs[0].location
    assert jobs[0].is_remote is True

    assert jobs[1].external_id == "4123456790"
    assert jobs[1].company == "CloudTR"
    assert jobs[1].location == "Ankara, Turkey"

    kept, _ = classify_and_filter(jobs, max_age_days=21)
    assert len(kept) == 2
    tiers = {j.title: j.tier for j in kept}
    assert tiers["Junior AI Engineer"] == "Katman 2 (TR Remote)"
    assert tiers["Linux Systems Engineer"] == "Katman 3 (TR Ofis/Hibrit)"


def test_parse_kariyernet_html_alert() -> None:
    html_body = """
    <html><body>
      <div>
        <a href="https://www.kariyer.net/is-ilani/ege-tech-yazilim-gelistirici-3900112?utm_source=email">Yazılım Geliştirici (Python)</a>
        <p>Ege Tech A.Ş.</p>
        <p>İzmir - Uzaktan</p>
      </div>
      <div>
        <a href="https://www.kariyer.net/is-ilani/ankara-savunma-gomulu-yazilim-3900113">Gömülü Sistem Mühendisi</a>
        <p>Ankara Savunma · Ankara</p>
      </div>
      <a href="https://www.kariyer.net/is-ilani/ege-tech-yazilim-gelistirici-3900112">Başvur</a>
    </body></html>
    """
    msg = _build_email(
        sender="Kariyer.net <ilan@kariyer.net>",
        subject="Sana uygun yeni iş ilanları",
        html_body=html_body,
    )
    jobs = parse_alert_email_message(msg)
    assert len(jobs) == 2
    assert jobs[0].source == "email:kariyernet"
    assert jobs[0].title == "Yazılım Geliştirici (Python)"
    assert jobs[0].company == "Ege Tech A.Ş."
    assert jobs[0].is_remote is True
    assert jobs[0].url == "https://www.kariyer.net/is-ilani/ege-tech-yazilim-gelistirici-3900112"

    assert jobs[1].company == "Ankara Savunma"
    assert jobs[1].location == "Ankara"


def test_parse_indeed_and_jooble_and_iskur_alerts() -> None:
    indeed_html = """
    <html><body>
      <div>
        <a href="https://tr.indeed.com/rc/clk?jk=9a8b7c6d5e4f&amp;from=ja">Junior Machine Learning Engineer</a>
        <p>Bosphorus AI - Istanbul, Turkey</p>
        <p>Build PyTorch inference pipelines.</p>
      </div>
    </body></html>
    """
    indeed_msg = _build_email(
        sender="Indeed <alert@indeed.com>",
        subject="1 new Machine Learning job in Turkey",
        html_body=indeed_html,
    )
    indeed_jobs = parse_alert_email_message(indeed_msg)
    assert len(indeed_jobs) == 1
    assert indeed_jobs[0].source == "email:indeed"
    assert indeed_jobs[0].external_id == "9a8b7c6d5e4f"
    assert indeed_jobs[0].url == "https://www.indeed.com/viewjob?jk=9a8b7c6d5e4f"
    assert indeed_jobs[0].company == "Bosphorus AI"
    assert indeed_jobs[0].location == "Istanbul, Turkey"

    jooble_html = """
    <html><body>
      <div>
        <a href="https://tr.jooble.org/desc/77889900?ckey=python">Python Backend Developer</a>
        <p>TeknoSoft</p>
        <p>Remote, Turkey</p>
      </div>
    </body></html>
    """
    jooble_msg = _build_email(
        sender="Jooble <alerts@tr.jooble.org>",
        subject="Yeni Python ilanları",
        html_body=jooble_html,
    )
    jooble_jobs = parse_alert_email_message(jooble_msg)
    assert len(jooble_jobs) == 1
    assert jooble_jobs[0].source == "email:jooble"
    assert jooble_jobs[0].external_id == "77889900"
    assert jooble_jobs[0].url == "https://tr.jooble.org/desc/77889900"
    assert jooble_jobs[0].is_remote is True

    iskur_html = """
    <html><body>
      <div>
        <a href="https://esube.iskur.gov.tr/Istihdam/AcikIsIlanDetay.aspx?uiID=0000881122">Bilişim Uzmanı</a>
        <p>Kamu Teknoloji Merkezi</p>
        <p>Ankara</p>
      </div>
    </body></html>
    """
    iskur_msg = _build_email(
        sender="İŞKUR <bilgilendirme@iskur.gov.tr>",
        subject="İŞKUR Açık İş İlanları",
        html_body=iskur_html,
    )
    iskur_jobs = parse_alert_email_message(iskur_msg)
    assert len(iskur_jobs) == 1
    assert iskur_jobs[0].source == "email:iskur"
    assert iskur_jobs[0].external_id == "0000881122"
    assert iskur_jobs[0].company == "Kamu Teknoloji Merkezi"


def test_parse_plain_text_alert_fallback() -> None:
    text_body = """
    New jobs matching your alert:

    Junior Python Developer
    Marmara Soft · Istanbul, Turkey (Remote)
    https://www.linkedin.com/comm/jobs/view/555666777/?trk=text-alert

    Unsubscribe: https://www.linkedin.com/psettings
    """
    msg = _build_email(
        sender="jobalerts-noreply@linkedin.com",
        subject="Job Alert: Junior Python Developer",
        text_body=text_body,
    )
    jobs = parse_alert_email_bytes(msg.as_bytes())
    assert len(jobs) == 1
    assert jobs[0].source == "email:linkedin"
    assert jobs[0].external_id == "555666777"
    assert jobs[0].title == "Junior Python Developer"
    assert jobs[0].company == "Marmara Soft"
    assert jobs[0].is_remote is True


def test_fetch_email_alert_jobs_disabled_and_readonly_examine(tmp_path: Path) -> None:
    disabled_settings = _make_settings(tmp_path, job_alert_imap_enabled=False)
    with patch("job_scout.email_alerts.imaplib.IMAP4_SSL") as imap_cls:
        assert fetch_email_alert_jobs(disabled_settings) == []
        imap_cls.assert_not_called()

    missing_creds = _make_settings(tmp_path, job_alert_imap_enabled=True, job_alert_imap_user="", job_alert_imap_password="")
    with patch("job_scout.email_alerts.imaplib.IMAP4_SSL") as imap_cls:
        assert fetch_email_alert_jobs(missing_creds) == []
        imap_cls.assert_not_called()

    sample_email = _build_email(
        sender="jobalerts-noreply@linkedin.com",
        subject="New AI jobs in Turkey",
        html_body='<a href="https://www.linkedin.com/jobs/view/99112233/">Junior AI Engineer</a><p>IzmirAI · Izmir, Turkey</p>',
    ).as_bytes()

    fake_conn = MagicMock()
    fake_conn.select.return_value = ("OK", [b"1"])
    fake_conn.search.side_effect = [
        ("OK", [b"10"]),  # linkedin.com
        ("OK", [b""]),
        ("OK", [b""]),
        ("OK", [b""]),
        ("OK", [b""]),
        ("OK", [b""]),
    ]
    fake_conn.fetch.return_value = ("OK", [(b"10 (BODY[] {200})", sample_email)])

    enabled_settings = _make_settings(
        tmp_path,
        job_alert_imap_enabled=True,
        job_alert_imap_user="user@gmail.com",
        job_alert_imap_password="app-password",
        job_alert_imap_folder="JobAlerts",
        job_alert_lookback_days=3,
    )
    with patch("job_scout.email_alerts.imaplib.IMAP4_SSL", return_value=fake_conn):
        jobs = fetch_email_alert_jobs(enabled_settings)

    assert len(jobs) == 1
    assert jobs[0].source == "email:linkedin"
    assert jobs[0].external_id == "99112233"
    fake_conn.select.assert_called_once_with("JobAlerts", readonly=True)
    fake_conn.fetch.assert_called_once_with(b"10", "(BODY.PEEK[])")
    fake_conn.logout.assert_called_once()
