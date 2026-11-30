"""Turning what the scan VM published into a ScanResult, against real scan output."""

import json
import shutil
from pathlib import Path

import pytest

from secreview.results import SEVERITIES, load_result
from secreview.session import SessionOutcome

FIXTURES = Path(__file__).parent / "fixtures"
BASE = "1111111111111111111111111111111111111111"
HEAD = "2222222222222222222222222222222222222222"
COMPLETED = SessionOutcome("sess_1", "completed", "")


@pytest.fixture
def run_dir(tmp_path):
    """A run directory as download_results leaves it, holding a real completed scan."""
    results = tmp_path / "results"
    results.mkdir()
    for name in ("findings.json", "scan-manifest.json"):
        shutil.copy(FIXTURES / name, results / name)
    (tmp_path / "status.json").write_text('{"status": "completed"}')
    return tmp_path


def edit_json(path: Path, change) -> None:
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data))


def test_real_scan_output_becomes_findings(run_dir):
    result = load_result(run_dir, COMPLETED, BASE, HEAD)

    assert result.status == "completed"
    assert result.reason == ""
    by_title = {finding.title: finding for finding in result.findings}
    assert len(result.findings) == 3
    ping = by_title["Shell command injection in `/ping`"]
    assert ping.severity == "high"
    assert ping.path == "sample-app/app.py"
    assert ping.line == 42
    assert ping.id == "csf_18c6c2bbcd4dfbbf5131e58b"
    assert ping.description.startswith("The unauthenticated `/ping` route")
    assert ping.remediation.startswith("Remove `shell=True`")
    assert all(finding.severity in SEVERITIES for finding in result.findings)


def test_coverage_summary_comes_from_the_manifest_scope(run_dir):
    result = load_result(run_dir, COMPLETED, BASE, HEAD)

    assert result.coverage_summary.startswith("Reviewed the complete one-file diff")


@pytest.mark.parametrize("turn_status", ["failed", "cancelled", "timeout", "error"])
def test_a_session_that_did_not_complete_is_incomplete_even_with_results(run_dir, turn_status):
    result = load_result(run_dir, SessionOutcome("sess_1", turn_status, "model refused"), BASE, HEAD)

    assert result.status == "incomplete"
    assert "model refused" in result.reason
    assert result.findings == ()


def test_no_run_directory_is_incomplete():
    result = load_result(None, COMPLETED, BASE, HEAD)

    assert result.status == "incomplete"
    assert result.reason


def test_a_failure_status_carries_its_reason(run_dir):
    (run_dir / "status.json").write_text('{"status": "failed", "reason": "fetch failed"}')

    result = load_result(run_dir, COMPLETED, BASE, HEAD)

    assert result.status == "incomplete"
    assert "fetch failed" in result.reason


@pytest.mark.parametrize("name", ["findings.json", "scan-manifest.json"])
def test_a_missing_result_file_is_incomplete_even_when_status_says_completed(run_dir, name):
    (run_dir / "results" / name).unlink()

    result = load_result(run_dir, COMPLETED, BASE, HEAD)

    assert result.status == "incomplete"
    assert name in result.reason


@pytest.mark.parametrize("name", ["findings.json", "scan-manifest.json", "status.json"])
def test_an_unreadable_file_is_incomplete(run_dir, name):
    path = run_dir / name if name == "status.json" else run_dir / "results" / name
    path.write_text("{not json")

    assert load_result(run_dir, COMPLETED, BASE, HEAD).status == "incomplete"


@pytest.mark.parametrize("field", ["baseRevision", "headRevision"])
def test_results_for_other_revisions_are_incomplete(run_dir, field):
    edit_json(
        run_dir / "results" / "scan-manifest.json",
        lambda data: data["scan"]["target"].__setitem__(field, "f" * 40),
    )

    result = load_result(run_dir, COMPLETED, BASE, HEAD)

    assert result.status == "incomplete"
    assert result.findings == ()


def test_a_manifest_that_is_not_completed_is_incomplete(run_dir):
    edit_json(run_dir / "results" / "scan-manifest.json", lambda data: data["scan"].__setitem__("status", "running"))

    assert load_result(run_dir, COMPLETED, BASE, HEAD).status == "incomplete"


def test_findings_of_another_scan_are_incomplete(run_dir):
    edit_json(run_dir / "results" / "findings.json", lambda data: data.__setitem__("scanId", "other"))

    assert load_result(run_dir, COMPLETED, BASE, HEAD).status == "incomplete"


def test_an_unknown_severity_counts_as_high(run_dir):
    edit_json(
        run_dir / "results" / "findings.json",
        lambda data: data["findings"][0]["severity"].__setitem__("level", "catastrophic"),
    )

    result = load_result(run_dir, COMPLETED, BASE, HEAD)

    assert result.status == "completed"
    assert sorted(f.severity for f in result.findings) == ["high", "high", "medium"]


def test_a_finding_without_a_location_is_kept(run_dir):
    edit_json(run_dir / "results" / "findings.json", lambda data: data["findings"][0].__setitem__("locations", []))

    result = load_result(run_dir, COMPLETED, BASE, HEAD)

    assert len(result.findings) == 3
    assert any(finding.path == "" and finding.line is None for finding in result.findings)


def test_a_malformed_finding_makes_the_scan_incomplete(run_dir):
    edit_json(run_dir / "results" / "findings.json", lambda data: data.__setitem__("findings", ["not an object"]))

    assert load_result(run_dir, COMPLETED, BASE, HEAD).status == "incomplete"


@pytest.mark.parametrize("line", ["1` @octocat <img src=x> `", 0, -3, True, 4.5, None, {"n": 1}])
def test_a_line_that_is_not_a_positive_integer_is_dropped(run_dir, line):
    edit_json(
        run_dir / "results" / "findings.json",
        lambda data: data["findings"][0]["locations"][0].__setitem__("startLine", line),
    )

    result = load_result(run_dir, COMPLETED, BASE, HEAD)

    assert result.status == "completed"
    assert result.findings[0].line is None
    assert result.findings[0].path == "sample-app/app.py"


@pytest.mark.parametrize("findings", [{}, "none", None, 0])
def test_findings_that_are_not_a_list_make_the_scan_incomplete(run_dir, findings):
    edit_json(run_dir / "results" / "findings.json", lambda data: data.__setitem__("findings", findings))

    assert load_result(run_dir, COMPLETED, BASE, HEAD).status == "incomplete"


SIGNED_URLS = [
    "https://bucket.s3.amazonaws.com/runs/9-1/status.json?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=abc123",
    # The form boto3 produced for the demo's us-east-1 bucket.
    "https://bucket.s3.amazonaws.com/runs/9-1/status.json?AWSAccessKeyId=ASIAEXAMPLE&Signature=abc123&Expires=1795916000",
]


@pytest.mark.parametrize("SIGNED", SIGNED_URLS)
def test_a_reason_never_carries_a_presigned_url(run_dir, SIGNED):
    from_session = load_result(run_dir, SessionOutcome("s", "failed", f"could not PUT {SIGNED} (403)"), BASE, HEAD)
    (run_dir / "status.json").write_text('{"status": "failed", "reason": "upload to %s failed"}' % SIGNED)
    from_vm = load_result(run_dir, COMPLETED, BASE, HEAD)

    for result in (from_session, from_vm):
        assert result.status == "incomplete"
        assert "Signature" not in result.reason
        assert "abc123" not in result.reason
    assert "could not PUT" in from_session.reason and "(403)" in from_session.reason
