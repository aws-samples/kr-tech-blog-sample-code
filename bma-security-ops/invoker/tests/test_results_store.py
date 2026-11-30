"""Fetching the result archive, the pass/fail decision, and the result file."""

import io
import tarfile

import pytest

from secreview.results import (
    Finding,
    ScanResult,
    download_results,
    exit_code,
    read_result,
    save_result,
)


def finding(severity: str) -> Finding:
    return Finding("f1", severity, "title", "app.py", 3, "description", "remediation")


def result(severities) -> ScanResult:
    return ScanResult("completed", "", tuple(finding(s) for s in severities), "3 files reviewed")


INCOMPLETE = ScanResult("incomplete", "model refused", (), "")


def archive(members) -> bytes:
    """Builds a .tar.gz from (name, kind) pairs; kind is 'file' or a symlink target."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, kind in members:
            info = tarfile.TarInfo(name)
            if kind == "file":
                data = b"{}"
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            else:
                info.type = tarfile.SYMTYPE
                info.linkname = kind
                tar.addfile(info)
    return buffer.getvalue()


class FakeS3:
    def __init__(self, objects):
        self.objects = objects

    def download_file(self, Bucket, Key, Filename):
        if (Bucket, Key) not in self.objects:
            raise RuntimeError("404 Not Found")
        with open(Filename, "wb") as handle:
            handle.write(self.objects[(Bucket, Key)])


def s3_with(archive_bytes=None, status=b'{"status": "completed"}'):
    objects = {}
    if status is not None:
        objects[("b", "runs/1/status.json")] = status
    if archive_bytes is not None:
        objects[("b", "runs/1/results.tar.gz")] = archive_bytes
    return FakeS3(objects)


def test_download_extracts_results_next_to_the_status(tmp_path):
    s3 = s3_with(archive([("./findings.json", "file"), ("./report.md", "file")]))

    run_dir = download_results(s3, "b", "1", tmp_path)

    assert run_dir == tmp_path
    assert (tmp_path / "status.json").read_bytes() == b'{"status": "completed"}'
    assert (tmp_path / "results" / "findings.json").is_file()
    assert (tmp_path / "results" / "report.md").is_file()


def test_download_without_any_status_returns_none(tmp_path):
    assert download_results(s3_with(status=None), "b", "1", tmp_path) is None


def test_download_keeps_a_failure_status_that_has_no_archive(tmp_path):
    s3 = s3_with(status=b'{"status": "failed", "reason": "fetch failed"}')

    assert download_results(s3, "b", "1", tmp_path) == tmp_path
    assert not (tmp_path / "results").exists()


@pytest.mark.parametrize(
    "member",
    [("../evil", "file"), ("/abs/evil", "file"), ("a/../../evil", "file"), ("link", "/etc/passwd")],
)
def test_unsafe_archive_is_rejected_without_extracting(tmp_path, member):
    dest = tmp_path / "run"
    dest.mkdir()
    s3 = s3_with(archive([("findings.json", "file"), member]))

    assert download_results(s3, "b", "1", dest) is None
    assert not (dest / "results").exists()
    assert not (tmp_path / "evil").exists()


def test_corrupt_archive_is_rejected(tmp_path):
    assert download_results(s3_with(b"not a tarball"), "b", "1", tmp_path) is None


@pytest.mark.parametrize(
    "severities, fail_on, expected",
    [
        (["low", "medium"], "high", 0),
        (["high"], "high", 1),
        (["critical"], "high", 1),
        (["medium"], "medium", 1),
        (["critical"], "none", 0),
        ([], "informational", 0),
    ],
)
def test_exit_code_compares_the_worst_finding_with_the_threshold(severities, fail_on, expected):
    assert exit_code(result(severities), fail_on) == expected


def test_incomplete_scan_fails_even_when_findings_are_ignored():
    assert exit_code(INCOMPLETE, "none") == 2


def test_unknown_threshold_is_an_error():
    with pytest.raises(ValueError):
        exit_code(result(["high"]), "severe")


def test_result_file_round_trips(tmp_path):
    original = result(["high", "low"])

    save_result(original, tmp_path / "out" / "result.json")

    assert read_result(tmp_path / "out" / "result.json") == original


def test_missing_result_file_reads_as_incomplete(tmp_path):
    loaded = read_result(tmp_path / "nope.json")

    assert loaded.status == "incomplete"
    assert loaded.reason
    assert loaded.findings == ()


def test_corrupt_result_file_reads_as_incomplete(tmp_path):
    path = tmp_path / "result.json"
    path.write_text('{"status": "completed"')

    assert read_result(path).status == "incomplete"
