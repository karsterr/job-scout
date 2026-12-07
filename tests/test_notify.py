from __future__ import annotations

import csv
import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from job_scout.config import Settings
from job_scout.models import JobEvaluation, JobPosting
from job_scout.notify import (
    push_to_google_sheets,
    sanitize_spreadsheet_cell,
    send_email_digest,
    send_ntfy_summary,
    write_reports,
)


def _make_settings(tmp_path: Path, **overrides) -> Settings:
    base = dict(
        gemini_api_key="",
        gemini_model="gemini-3.5-flash-lite",
        ntfy_url="http://127.0.0.1:8108/job-scout",
        uptime_kuma_push_url="",
        sheets_webhook_url="https://example.com/webhook",
        sheets_webhook_token="secret",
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
        base_dir=tmp_path,
        db_path=tmp_path / "test_job_scout.db",
        reports_dir=tmp_path / "reports",
        profile_path=tmp_path / "profile.md",
        companies_path=tmp_path / "companies.json",
    )
    base.update(overrides)
    return Settings(**base)


def _job(ext_id: str, pre_score: int = 80, tier: str = "Katman 1 (Global/EU Remote & Visa)") -> JobPosting:
    return JobPosting(
        source="greenhouse",
        external_id=ext_id,
        company="TestCo",
        title=f"Junior ML Engineer {ext_id}",
        location="Remote",
        url=f"https://example.com/{ext_id}",
        description="",
        tier=tier,
        pre_score=pre_score,
        freshness_tag="<24h",
    )


def test_send_ntfy_handles_single_word_tier_without_index_error(tmp_path: Path) -> None:
    job = _job("42", pre_score=80, tier="Red")
    ev = JobEvaluation(
        job_key=job.job_key,
        score=80,
        tier="Red",
        junior_friendly=True,
        visa_or_relocation_signal="none",
        match_reason="ok",
        gap_or_risk="none",
        highlight_projects=[],
        followup_draft="",
    )
    mock_resp = MagicMock(status_code=200)
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = mock_resp

    with patch("job_scout.notify.httpx.Client", return_value=mock_client):
        notified = send_ntfy_summary([job], {job.job_key: ev}, {"total_fetched": 1, "kept": 1}, _make_settings(tmp_path))
    assert notified == [job.job_key]


def test_send_ntfy_marks_all_qualifying_hits_beyond_top_5(tmp_path: Path) -> None:
    jobs = [_job(str(i), pre_score=70 + i) for i in range(7)]
    mock_resp = MagicMock(status_code=200)
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = mock_resp

    with patch("job_scout.notify.httpx.Client", return_value=mock_client):
        notified = send_ntfy_summary(jobs, {}, {"total_fetched": 7, "kept": 7}, _make_settings(tmp_path))

    assert len(notified) == 7
    assert set(notified) == {j.job_key for j in jobs}
    sent_body = mock_client.__enter__.return_value.post.call_args.kwargs["content"].decode("utf-8")
    assert "+2 ilan daha" in sent_body


def test_send_ntfy_swallows_network_error_and_non_2xx(tmp_path: Path) -> None:
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.side_effect = RuntimeError("connection refused")
    with patch("job_scout.notify.httpx.Client", return_value=mock_client):
        notified = send_ntfy_summary([_job("1")], {}, {"total_fetched": 5, "kept": 1}, _make_settings(tmp_path))
    assert notified == []

    bad_resp = MagicMock(status_code=503)
    mock_client2 = MagicMock()
    mock_client2.__enter__.return_value.post.return_value = bad_resp
    with patch("job_scout.notify.httpx.Client", return_value=mock_client2):
        notified2 = send_ntfy_summary([_job("1")], {}, {"total_fetched": 5, "kept": 1}, _make_settings(tmp_path))
    assert notified2 == []


def test_sheets_webhook_checks_ok_flag_on_http_200(tmp_path: Path) -> None:
    job = _job("99", pre_score=75)
    red_job = _job("100", pre_score=80, tier="Red")
    low_job = _job("101", pre_score=30)

    bad_resp = MagicMock(status_code=200, text='{"ok":false,"error":"unauthorized"}')
    bad_resp.json.return_value = {"ok": False, "error": "unauthorized"}
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = bad_resp

    with patch("job_scout.notify.httpx.Client", return_value=mock_client):
        pushed = push_to_google_sheets([job, red_job, low_job], {}, _make_settings(tmp_path))
    assert pushed == 0

    ok_resp = MagicMock(status_code=200, text='{"ok":true}')
    ok_resp.json.return_value = {"ok": True}
    mock_client.__enter__.return_value.post.return_value = ok_resp
    with patch("job_scout.notify.httpx.Client", return_value=mock_client):
        pushed_ok = push_to_google_sheets([job, red_job, low_job], {}, _make_settings(tmp_path))
    assert pushed_ok == 1


def test_email_digest_sends_when_configured_independently_of_ntfy(tmp_path: Path) -> None:
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir(parents=True)
    md_path, csv_path = write_reports([_job("1", pre_score=82)], {}, reports_dir)
    assert md_path.is_file()
    assert csv_path.is_file()

    settings = _make_settings(
        tmp_path,
        ntfy_url="",
        smtp_user="sender@example.com",
        smtp_app_password="app-password",
        digest_to_email="dest@example.com",
    )
    mock_smtp = MagicMock()
    with patch("job_scout.notify.smtplib.SMTP", return_value=mock_smtp):
        send_email_digest(md_path, settings, hit_count=1)
    mock_smtp.__enter__.return_value.send_message.assert_called_once()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("=HYPERLINK(\"http://evil\",\"x\")", "'=HYPERLINK(\"http://evil\",\"x\")"),
        ("+1+1", "'+1+1"),
        ("-2+3", "'-2+3"),
        ("@SUM(1,1)", "'@SUM(1,1)"),
        ("\t=1+1", "'\t=1+1"),
        ("\r=1+1", "'\r=1+1"),
        ("\tplain", "'\tplain"),
        ("\rplain", "'\rplain"),
        ("   =CMD|' /C calc'!A0", "'   =CMD|' /C calc'!A0"),
        ("\n+IMPORTXML(\"http://evil\",\"//a\")", "'\n+IMPORTXML(\"http://evil\",\"//a\")"),
        ("  \tfoo", "'  \tfoo"),
        ("'=already_escaped", "'=already_escaped"),
        ("Acme Corp", "Acme Corp"),
        ("https://example.com/jobs/1", "https://example.com/jobs/1"),
        ("<24h", "<24h"),
        ("", ""),
        (None, ""),
    ],
)
def test_sanitize_spreadsheet_cell(raw: object, expected: str) -> None:
    assert sanitize_spreadsheet_cell(raw) == expected


def test_write_reports_and_sheets_webhook_neutralize_formula_injection(tmp_path: Path) -> None:
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir(parents=True)

    evil_job = JobPosting(
        source="rss:weworkremotely",
        external_id="evil-1",
        company="=HYPERLINK(\"http://evil.test\",\"Click\")",
        title="  +CMD|' /C calc'!A0",
        location="@SUM(1,1)",
        url="https://example.com/job/evil-1",
        description="",
        tier="Katman 1 (Global/EU Remote & Visa)",
        pre_score=85,
        freshness_tag="<24h",
    )
    evil_ev = JobEvaluation(
        job_key=evil_job.job_key,
        score=88,
        tier="Katman 1 (Global/EU Remote & Visa)",
        junior_friendly=True,
        visa_or_relocation_signal="-reloc",
        match_reason="\t=IMPORTXML(\"http://evil.test\",\"//a\")",
        gap_or_risk="\r-risk",
        highlight_projects=["=proj1", "proj2"],
        followup_draft="  @hello",
    )

    _, csv_path = write_reports([evil_job], {evil_job.job_key: evil_ev}, reports_dir)
    with csv_path.open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 1
    row = rows[0]
    assert row["company"].startswith("'=")
    assert row["title"].startswith("'  +")
    assert row["location"].startswith("'@")
    assert row["visa_signal"].startswith("'-")
    assert row["match_reason"].startswith("'\t=")
    assert row["gap_or_risk"].startswith("'\r-")
    assert row["highlight_projects"].startswith("'=")
    assert row["followup_draft"].startswith("'  @")

    ok_resp = MagicMock(status_code=200, text='{"ok":true}')
    ok_resp.json.return_value = {"ok": True}
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = ok_resp

    with patch("job_scout.notify.httpx.Client", return_value=mock_client):
        pushed = push_to_google_sheets([evil_job], {evil_job.job_key: evil_ev}, _make_settings(tmp_path))
    assert pushed == 1

    sent_payload = mock_client.__enter__.return_value.post.call_args.kwargs["json"]
    sent_row = sent_payload["rows"][0]
    assert sent_row[1] == 88  # score stays numeric for sheet sorting
    assert sent_row[2].startswith("'=")  # company
    assert sent_row[3].startswith("'  +")  # title
    assert sent_row[7].startswith("'@")  # location
    assert sent_row[9].startswith("'-")  # visa_or_relocation_signal
    assert sent_row[10].startswith("'\t=")  # match_reason
    assert sent_row[11].startswith("'\r-")  # gap_or_risk
    assert sent_row[12].startswith("'=")  # highlight_projects
    assert sent_row[13].startswith("'  @")  # followup_draft


def test_apps_script_fail_closed_and_formula_sanitization() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    gs_path = repo_root / "apps_script_webhook.gs"
    source = gs_path.read_text(encoding="utf-8")

    # Static guarantees even if node is unavailable
    assert "getConfiguredToken" in source
    assert "sanitizeRow" in source
    assert "webhook_not_configured" in source

    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not available for Apps Script runtime verification")

    harness = r"""
const fs = require("fs");
const vm = require("vm");
const code = fs.readFileSync(process.argv[1], "utf8");

function runScenario(propToken, reqBody) {
  const appended = [];
  const fakeSheet = {
    getLastRow: () => appended.length,
    appendRow: (r) => appended.push(r),
    setFrozenRows: () => {},
    getRange: () => ({
      getValues: () => appended.slice(1),
      setValues: () => {},
      sort: () => {},
    }),
  };
  const ctx = {
    PropertiesService: {
      getScriptProperties: () => ({
        getProperty: (k) => (k === "SECRET_TOKEN" ? propToken : null),
      }),
    },
    SpreadsheetApp: {
      getActiveSpreadsheet: () => ({
        getSheetByName: () => fakeSheet,
        insertSheet: () => fakeSheet,
      }),
    },
    ContentService: {
      MimeType: { JSON: "application/json" },
      createTextOutput: (txt) => ({
        _txt: txt,
        setMimeType() { return this; },
      }),
    },
  };
  vm.createContext(ctx);
  vm.runInContext(code, ctx);
  const out = ctx.doPost({ postData: { contents: JSON.stringify(reqBody) } });
  return { response: JSON.parse(out._txt), appended };
}

const rEmpty = runScenario("", { token: "", rows: [] });
const rPlaceholder = runScenario("BURAYA_GIZLI_TOKEN_YAZ", { token: "BURAYA_GIZLI_TOKEN_YAZ", rows: [] });
const rWrong = runScenario("super-secret-123", { token: "wrong", rows: [] });
const rValid = runScenario("super-secret-123", {
  token: "super-secret-123",
  rows: [[
    "2026-12-07", 90, "=CMD()", "  +1+1", "https://example.com/1", "Yeni",
    "Katman 1", "\t@SUM(1,1)", "<24h", "-visa", "'=already", "normal",
    "proj", "draft", "rss:wwr", "gemini", "rss:wwr:acme:1"
  ]],
});

console.log(JSON.stringify({ rEmpty, rPlaceholder, rWrong, rValid }));
"""
    proc = subprocess.run(
        [node_bin, "-e", harness, str(gs_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(proc.stdout)

    assert data["rEmpty"]["response"] == {"ok": False, "error": "webhook_not_configured"}
    assert data["rPlaceholder"]["response"] == {"ok": False, "error": "webhook_not_configured"}
    assert data["rWrong"]["response"] == {"ok": False, "error": "unauthorized"}
    assert data["rValid"]["response"] == {"ok": True, "added": 1, "updated": 0}

    # appended[0] is HEADERS, appended[1] is the sanitized incoming row
    written = data["rValid"]["appended"][1]
    assert written[1] == 90  # numeric score preserved
    assert written[2] == "'=CMD()"
    assert written[3] == "'  +1+1"
    assert written[7] == "'\t@SUM(1,1)"
    assert written[9] == "'-visa"
    assert written[10] == "'=already"  # idempotent, not double-quoted
    assert written[11] == "normal"
