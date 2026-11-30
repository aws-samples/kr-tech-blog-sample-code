"""`secreview report-github`: the comment, the SARIF file, and the exit code."""

import json

import httpx
import pytest

from secreview import cli
from secreview.report import MARKER
from secreview.results import Finding, ScanResult, save_result


def finding(severity):
    return Finding("f1", severity, f"A {severity} finding", "sample-app/app.py", 42, "description", "fix it")


class Github:
    def __init__(self, status=201):
        self.status = status
        self.posted = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=[])
        self.posted.append((request.url.path, json.loads(request.content)["body"]))
        return httpx.Response(self.status, json={})


@pytest.fixture
def github(monkeypatch):
    api = Github()
    monkeypatch.setenv("GITHUB_TOKEN", "token")
    monkeypatch.setattr(
        cli,
        "_github_client",
        lambda token: httpx.Client(transport=httpx.MockTransport(api.handler), base_url="https://api.github.com"),
    )
    return api


def report(tmp_path, *extra, fail_on="high"):
    return cli.main(
        ["report-github", "--result", str(tmp_path / "result.json"), "--repo", "o/r", "--pr", "7",
         "--fail-on", fail_on, "--model", "openai.gpt-5.6-sol", "--run-url", "https://example/run/1",
         "--sarif-out", str(tmp_path / "results.sarif"), *extra]
    )


def test_blocking_finding_fails_the_check_and_is_reported(github, tmp_path):
    save_result(ScanResult("completed", "", (finding("high"), finding("low")), "1 file"), tmp_path / "result.json")

    assert report(tmp_path) == 1

    path, body = github.posted[0]
    assert path == "/repos/o/r/issues/7/comments"
    assert body.startswith(MARKER) and "A high finding" in body
    sarif = json.loads((tmp_path / "results.sarif").read_text())
    assert len(sarif["runs"][0]["results"]) == 2


def test_findings_below_the_threshold_pass(github, tmp_path):
    save_result(ScanResult("completed", "", (finding("medium"),), "1 file"), tmp_path / "result.json")

    assert report(tmp_path) == 0
    assert "발견 없음" in github.posted[0][1]


def test_missing_result_file_is_reported_as_incomplete_and_fails(github, tmp_path):
    assert report(tmp_path) == 2

    assert "스캔 미완료" in github.posted[0][1]
    assert not (tmp_path / "results.sarif").exists()


def test_incomplete_scan_fails_even_when_findings_do_not_block(github, tmp_path):
    save_result(ScanResult("incomplete", "모델 거부", (), ""), tmp_path / "result.json")

    assert report(tmp_path, fail_on="none") == 2
    assert "모델 거부" in github.posted[0][1]


def test_a_comment_that_cannot_be_posted_fails_a_passing_scan(github, tmp_path):
    github.status = 403
    save_result(ScanResult("completed", "", (), "1 file"), tmp_path / "result.json")

    assert report(tmp_path) == 3


def test_a_comment_that_cannot_be_posted_keeps_the_scan_failure_code(github, tmp_path):
    github.status = 403
    save_result(ScanResult("completed", "", (finding("critical"),), "1 file"), tmp_path / "result.json")

    assert report(tmp_path) == 1


def test_missing_token_exits_64(github, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_TOKEN")

    assert report(tmp_path) == 64
    assert "GITHUB_TOKEN" in capsys.readouterr().err


def test_unknown_threshold_is_a_usage_error(github, tmp_path):
    with pytest.raises(SystemExit):
        report(tmp_path, fail_on="severe")
