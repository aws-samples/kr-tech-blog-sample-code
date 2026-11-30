"""Runs the scan VM's shell scripts against a local HTTP server."""

import http.server
import io
import json
import subprocess
import tarfile
import threading
from pathlib import Path

import pytest

SCAN = Path(__file__).resolve().parents[2] / "SecReviewAgent/app/agent/scan"


def git(*args) -> str:
    result = subprocess.run(["git", *map(str, args)], check=True, capture_output=True, text=True)
    return result.stdout.strip()


def run(script: str, *args, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(SCAN / script), *map(str, args)], check=check, capture_output=True, text=True
    )


class Server(http.server.ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.files: dict[str, bytes] = {}
        self.put: dict[str, bytes] = {}
        self.reject_put: set[str] = set()

    def url(self, name: str) -> str:
        return f"http://127.0.0.1:{self.server_port}/{name}"


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = self.server.files.get(self.path.lstrip("/"))
        self.send_response(200 if body is not None else 404)
        self.end_headers()
        self.wfile.write(body or b"")

    def do_PUT(self):
        name = self.path.lstrip("/")
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if name in self.server.reject_put:
            self.send_response(403)
        else:
            self.server.put[name] = body
            self.send_response(200)
        self.end_headers()


@pytest.fixture
def server():
    srv = Server()
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()


@pytest.fixture
def revisions(server, tmp_path):
    """Serves a bundle holding refs/secreview/{base,head}; returns (base, head)."""
    repo = tmp_path / "origin"
    git("init", "-q", "-b", "main", repo)
    git("-C", repo, "config", "user.email", "test@example.com")
    git("-C", repo, "config", "user.name", "Test")
    (repo / "a.txt").write_text("one\n")
    git("-C", repo, "add", ".")
    git("-C", repo, "commit", "-q", "-m", "base")
    base = git("-C", repo, "rev-parse", "HEAD")
    (repo / "a.txt").write_text("two\n")
    git("-C", repo, "commit", "-q", "-am", "head")
    head = git("-C", repo, "rev-parse", "HEAD")
    git("-C", repo, "update-ref", "refs/secreview/base", base)
    git("-C", repo, "update-ref", "refs/secreview/head", head)
    bundle = tmp_path / "source.bundle"
    git("-C", repo, "bundle", "create", bundle, "refs/secreview/base", "refs/secreview/head")
    server.files["source.bundle"] = bundle.read_bytes()
    return base, head


@pytest.fixture
def scan_dir(tmp_path):
    path = tmp_path / "scan"
    path.mkdir()
    (path / "findings.json").write_text('{"findings": []}')
    (path / "report.md").write_text("# report\n")
    return path


def tar_names(data: bytes) -> set[str]:
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        return {name.removeprefix("./") for name in tar.getnames()}


def test_fetch_checks_out_head_and_keeps_base(server, revisions, tmp_path):
    base, head = revisions
    dest = tmp_path / "repo"

    run("fetch_source.sh", server.url("source.bundle"), head, dest)

    assert git("-C", dest, "rev-parse", "HEAD") == head
    assert git("-C", dest, "rev-parse", "refs/secreview/base") == base
    assert (dest / "a.txt").read_text() == "two\n"


def test_fetch_fails_on_unknown_sha(server, revisions, tmp_path):
    result = run("fetch_source.sh", server.url("source.bundle"), "0" * 40, tmp_path / "r", check=False)

    assert result.returncode != 0


def test_fetch_fails_when_download_is_refused(server, tmp_path):
    result = run("fetch_source.sh", server.url("missing.bundle"), "0" * 40, tmp_path / "r", check=False)

    assert result.returncode != 0


def test_publish_uploads_archive_then_status(server, scan_dir):
    run("publish_results.sh", scan_dir, server.url("results.tar.gz"), server.url("status.json"))

    assert tar_names(server.put["results.tar.gz"]) >= {"findings.json", "report.md"}
    assert json.loads(server.put["status.json"]) == {"status": "completed"}


def test_publish_without_findings_reports_failure(server, tmp_path):
    result = run(
        "publish_results.sh", tmp_path, server.url("results.tar.gz"), server.url("status.json"), check=False
    )

    assert result.returncode == 1
    assert json.loads(server.put["status.json"]) == {"status": "failed", "reason": "findings.json missing"}
    assert "results.tar.gz" not in server.put


def test_publish_does_not_report_completed_when_archive_upload_fails(server, scan_dir):
    server.reject_put.add("results.tar.gz")

    result = run(
        "publish_results.sh", scan_dir, server.url("results.tar.gz"), server.url("status.json"), check=False
    )

    assert result.returncode != 0
    assert "status.json" not in server.put


def test_failure_reason_is_json_escaped(server):
    run("publish_failure.sh", 'bad "quote"\nline', server.url("status.json"))

    assert json.loads(server.put["status.json"]) == {"status": "failed", "reason": 'bad "quote"\nline'}
