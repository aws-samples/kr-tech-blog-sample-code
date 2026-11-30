import pytest

from secreview.session import SessionOutcome, build_input, run_session
from secreview.transfer import RunUrls

ARN = "arn:aws:bedrock-agentcore:us-east-1:111122223333:runtime/Demo_agent-abc"
ROLE = "arn:aws:iam::111122223333:role/session"
URLS = RunUrls("9-1", "https://s3/source?x=1", "https://s3/results?x=2", "https://s3/status?x=3")
BASE = "a" * 40
HEAD = "b" * 40


class Event:
    def __init__(self, data):
        self.data = data

    def model_dump(self, **kwargs):
        return self.data


class Stream:
    def __init__(self, events):
        self.events = events

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        for event in self.events:
            if isinstance(event, BaseException):
                raise event
            yield Event(event)


CREATED = {"type": "agent.session.created", "session": {"id": "sess_1"}}
DELTA = {"type": "agent.session.turn.output_text.delta", "delta": "working"}


def turn(end, error=None):
    return {"type": f"agent.session.turn.{end}", "turn": {"error": error}}


class FakeClient:
    """Stands in for OpenAI().beta.agents.sessions."""

    def __init__(self, events=None, create_error=None):
        self.events = events if events is not None else [CREATED, DELTA, turn("completed")]
        self.create_error = create_error
        self.created = None
        self.deleted = []
        self.beta = self
        self.agents = self
        self.sessions = self

    def create(self, **kwargs):
        self.created = kwargs
        if self.create_error:
            raise self.create_error
        return Stream(self.events)

    def delete(self, session_id):
        self.deleted.append(session_id)


def run(client, **overrides):
    args = dict(model="m", runtime_arn=ARN, role_arn=ROLE, input_text="x")
    return run_session(client, **(args | overrides))


def test_create_request_names_the_runtime_role_model_and_input():
    client = FakeClient()

    run(client, input_text="do the review")

    assert client.created["environment"] == {
        "type": "aws_bedrock_agentcore",
        "runtime_arn": ARN,
        "runtime_qualifier": "DEFAULT",
        "workspace_directory": "/home/app/workspace",
        "capability_directories": ["/opt/bma/plugins"],
    }
    assert client.created["extra_body"] == {"role_arn": ROLE}
    assert client.created["stream"] is True
    assert client.created["agent"]["model"] == "m"
    assert client.created["input"] == "do the review"


def test_create_request_attaches_the_codex_security_mcp_server():
    client = FakeClient()

    run(client)

    assert client.created["agent"]["tools"] == [
        {
            "type": "mcp",
            "server_label": "codex_security",
            "transport": {
                "type": "stdio",
                "command": "/opt/bma/plugins/codex-security/scripts/launch_codex_security_mcp",
                "args": ["--stdio"],
                "cwd": "/opt/bma/plugins/codex-security",
                "env": {},
                "env_vars": ["HOME", "PATH", "CODEX_HOME", "TMPDIR"],
            },
        }
    ]


@pytest.mark.parametrize("end", ["completed", "failed", "cancelled"])
def test_turn_end_becomes_the_outcome(end):
    outcome = run(FakeClient([CREATED, DELTA, turn(end, error="model refused")]))

    assert outcome == SessionOutcome("sess_1", end, "model refused")


def test_session_is_deleted_after_the_turn_ends():
    client = FakeClient()

    run(client)

    assert client.deleted == ["sess_1"]


def test_timeout_stops_waiting_and_deletes_the_session():
    client = FakeClient([CREATED, DELTA, DELTA, turn("completed")])

    outcome = run(client, timeout_s=0)

    assert outcome.turn_status == "timeout"
    assert outcome.session_id == "sess_1"
    assert client.deleted == ["sess_1"]


def test_interrupt_deletes_the_session_and_propagates():
    client = FakeClient([CREATED, KeyboardInterrupt()])

    with pytest.raises(KeyboardInterrupt):
        run(client)

    assert client.deleted == ["sess_1"]


def test_create_failure_becomes_an_error_outcome():
    outcome = run(FakeClient(create_error=RuntimeError("access denied to model")))

    assert outcome.session_id is None
    assert outcome.turn_status == "error"
    assert "access denied to model" in outcome.detail


def test_stream_failure_becomes_an_error_outcome_and_deletes_the_session():
    client = FakeClient([CREATED, RuntimeError("connection reset")])

    outcome = run(client)

    assert outcome.turn_status == "error"
    assert "connection reset" in outcome.detail
    assert client.deleted == ["sess_1"]


def test_stream_ending_without_a_turn_end_is_an_error():
    outcome = run(FakeClient([CREATED, DELTA]))

    assert outcome.turn_status == "error"


def test_delete_failure_does_not_hide_the_outcome():
    client = FakeClient()
    client.delete = lambda session_id: (_ for _ in ()).throw(RuntimeError("gone"))

    assert run(client).turn_status == "completed"


def test_input_names_the_skill_and_carries_every_value():
    text = build_input(URLS, BASE, HEAD)

    for part in ("pr-security-review", URLS.source_get, URLS.results_put, URLS.status_put, BASE, HEAD):
        assert part in text


def test_a_stalled_stream_is_bounded_by_the_request_timeout():
    client = FakeClient()

    run(client, timeout_s=900)

    assert client.created["timeout"] == 900


SIGNED = "https://bucket.s3.amazonaws.com/runs/9-1/source.bundle?AWSAccessKeyId=ASIAEXAMPLE&Signature=abc123&Expires=1795916000"


def done(item):
    return {"type": "agent.session.turn.item.done", "item": item}


def command(text, exit_code=0):
    return {"type": "command_execution", "command": text, "exit_code": exit_code, "status": "completed"}


def logged(*events):
    lines = []
    run(FakeClient([CREATED, *events, turn("completed")]), log=lines.append)
    return lines


def test_a_finished_command_is_logged_once_with_its_exit_code():
    started = {"type": "agent.session.turn.item.added", "item": command("git status", None)}

    assert logged(started, done(command("git status", 1))) == ["$ git status (exit 1)"]


def test_a_finished_tool_call_is_logged_by_server_and_name():
    call = {
        "type": "mcp_call",
        "server_label": "codex_security",
        "name": "complete_codex_security_scan",
        "arguments": '{"scanId": "s"}',
        "status": "completed",
    }

    assert logged(done(call)) == ["tool codex_security.complete_codex_security_scan (completed)"]


def test_the_agents_messages_are_not_logged():
    message = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "published"}]}

    assert logged(done(message)) == []


def test_a_logged_command_never_carries_a_presigned_url():
    (line,) = logged(done(command(f"""/bin/bash -lc 'fetch_source.sh "{SIGNED}" "{HEAD}" repo'""")))

    assert "abc123" not in line and "ASIAEXAMPLE" not in line
    assert line.startswith("$ /bin/bash -lc 'fetch_source.sh \"")
    assert line.endswith(f"""" "{HEAD}" repo' (exit 0)""")


def test_a_logged_command_has_no_line_breaks_or_control_characters():
    (line,) = logged(done(command("cat <<EOF\nfirst\r\n\x1b[2Ksecond\nEOF")))

    assert not any(ord(char) < 32 for char in line)
    assert "first" in line and "second" in line
