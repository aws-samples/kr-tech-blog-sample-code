"""`secreview scan` end to end, with only S3 and the BMA service replaced by fakes.

The fake BMA service plays the scan VM: it reads the presigned URLs from the
session input and publishes real Codex Security output for those revisions.
"""

import io
import json
import re
import tarfile
from pathlib import Path

import pytest

from secreview import cli
from secreview.results import read_result

FIXTURES = Path(__file__).parent / "fixtures"
ENV = {
    "AWS_REGION": "us-east-1",
    "SCAN_BUCKET": "bucket",
    "BMA_RUNTIME_ARN": "arn:aws:bedrock-agentcore:us-east-1:111122223333:runtime/x",
    "BMA_SESSION_ROLE_ARN": "arn:aws:iam::111122223333:role/session",
    "BMA_MODEL_ID": "openai.gpt-5.6-sol",
}


class FakeS3:
    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.fail_uploads = False
        self.expires: list[int] = []

    def upload_file(self, Filename, Bucket, Key):
        if self.fail_uploads:
            raise RuntimeError("AccessDenied")
        self.objects[Key] = Path(Filename).read_bytes()

    def generate_presigned_url(self, ClientMethod, Params, ExpiresIn):
        self.expires.append(ExpiresIn)
        return f"fake://{Params['Key']}"

    def download_file(self, Bucket, Key, Filename):
        if Key not in self.objects:
            raise RuntimeError("404")
        Path(Filename).write_bytes(self.objects[Key])


class Event:
    def __init__(self, data):
        self.data = data

    def model_dump(self, **kwargs):
        return self.data


class Stream(list):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeBma:
    """Each session takes the next scripted behavior: 'completed' or 'failed'."""

    def __init__(self, s3, script):
        self.s3 = s3
        self.script = list(script)
        self.inputs = []
        self.items = []  # item events every session emits before its turn ends
        self.beta = self.agents = self.sessions = self

    def create(self, **kwargs):
        text = kwargs["input"]
        self.inputs.append(text)
        behavior = self.script.pop(0)
        values = dict(re.findall(r"^(\w+)=(.+)$", text, flags=re.M))
        if behavior == "completed":
            self._publish(values)
        created = {"type": "agent.session.created", "session": {"id": f"sess_{len(self.inputs)}"}}
        error = None if behavior == "completed" else "model refused"
        end = {"type": f"agent.session.turn.{behavior}", "turn": {"error": error}}
        return Stream([Event(created), *map(Event, self.items), Event(end)])

    def delete(self, session_id):
        pass

    def _publish(self, values):
        manifest = json.loads((FIXTURES / "scan-manifest.json").read_text())
        manifest["scan"]["target"]["baseRevision"] = values["BASE"]
        manifest["scan"]["target"]["headRevision"] = values["HEAD"]
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
            for name, data in (
                ("./findings.json", (FIXTURES / "findings.json").read_bytes()),
                ("./scan-manifest.json", json.dumps(manifest).encode()),
            ):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        self.s3.objects[values["RESULTS_URL"].removeprefix("fake://")] = buffer.getvalue()
        self.s3.objects[values["STATUS_URL"].removeprefix("fake://")] = b'{"status": "completed"}'


@pytest.fixture
def world(monkeypatch):
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    s3 = FakeS3()

    def start(script):
        bma = FakeBma(s3, script)
        monkeypatch.setattr(cli, "_s3_client", lambda region: s3)
        monkeypatch.setattr(cli, "make_client", lambda region: bma)
        return bma

    start.s3 = s3
    return start


def scan(tmp_repo, out, *extra):
    return cli.main(
        ["scan", "--repo-dir", str(tmp_repo.path), "--base", tmp_repo.base, "--head", tmp_repo.head,
         "--run-id", "9-1", "--out", str(out), *extra]
    )


def test_completed_scan_writes_the_findings_and_exits_zero(world, tmp_repo, tmp_path):
    bma = world(["completed"])

    assert scan(tmp_repo, tmp_path / "out") == 0

    result = read_result(tmp_path / "out" / "result.json")
    assert result.status == "completed"
    assert len(result.findings) == 3
    assert "runs/9-1/source.bundle" in world.s3.objects
    assert len(bma.inputs) == 1


def test_incomplete_scan_still_exits_zero_and_records_why(world, tmp_repo, tmp_path):
    world(["failed"])

    assert scan(tmp_repo, tmp_path / "out") == 0

    result = read_result(tmp_path / "out" / "result.json")
    assert result.status == "incomplete"
    assert "model refused" in result.reason


def test_no_retry_by_default(world, tmp_repo, tmp_path):
    bma = world(["failed", "completed"])

    scan(tmp_repo, tmp_path / "out")

    assert len(bma.inputs) == 1
    assert read_result(tmp_path / "out" / "result.json").status == "incomplete"


def test_retry_runs_a_second_session_under_a_new_run_id(world, tmp_repo, tmp_path):
    bma = world(["failed", "completed"])

    scan(tmp_repo, tmp_path / "out", "--retries", "1")

    assert len(bma.inputs) == 2
    assert "runs/9-1/" in bma.inputs[0]
    assert "runs/9-1-r1/" in bma.inputs[1]
    assert read_result(tmp_path / "out" / "result.json").status == "completed"


def test_no_retry_after_a_completed_scan(world, tmp_repo, tmp_path):
    bma = world(["completed", "completed"])

    scan(tmp_repo, tmp_path / "out", "--retries", "1")

    assert len(bma.inputs) == 1


def test_missing_environment_exits_64_and_names_the_variables(world, tmp_repo, tmp_path, monkeypatch, capsys):
    world(["completed"])
    monkeypatch.delenv("SCAN_BUCKET")
    monkeypatch.delenv("BMA_MODEL_ID")

    assert scan(tmp_repo, tmp_path / "out") == 64

    error = capsys.readouterr().err
    assert "SCAN_BUCKET" in error and "BMA_MODEL_ID" in error


def test_a_failure_before_the_session_is_recorded_as_incomplete(world, tmp_repo, tmp_path):
    bma = world(["completed"])
    world.s3.fail_uploads = True

    assert scan(tmp_repo, tmp_path / "out") == 0

    result = read_result(tmp_path / "out" / "result.json")
    assert result.status == "incomplete"
    assert "AccessDenied" in result.reason
    assert bma.inputs == []


def test_presigned_urls_expire_shortly_after_the_scan_timeout(world, tmp_repo, tmp_path):
    world(["completed"])

    scan(tmp_repo, tmp_path / "out", "--timeout", "600")

    assert world.s3.expires == [900, 900, 900]


COMMAND = {
    "type": "agent.session.turn.item.done",
    "item": {"type": "command_execution", "command": "git status", "exit_code": 0, "status": "completed"},
}


def test_scan_prints_what_the_agent_ran(world, tmp_repo, tmp_path, capsys):
    world(["completed"]).items = [COMMAND]

    scan(tmp_repo, tmp_path / "out")

    assert "[agent] $ git status (exit 0)\n" in capsys.readouterr().out


def test_scan_in_github_actions_stops_workflow_commands_around_the_agent_lines(
    world, tmp_repo, tmp_path, capsys, monkeypatch
):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    world(["completed"]).items = [COMMAND]

    scan(tmp_repo, tmp_path / "out")

    lines = capsys.readouterr().out.splitlines()
    token = re.fullmatch(r"::stop-commands::([0-9a-f]{32})", lines[0]).group(1)
    assert lines[1:] == ["[agent] $ git status (exit 0)", f"::{token}::", "scan completed: 3 findings"]


def test_scan_outside_github_actions_prints_no_workflow_commands(world, tmp_repo, tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    world(["completed"]).items = [COMMAND]

    scan(tmp_repo, tmp_path / "out")

    assert "::" not in capsys.readouterr().out
