import json

import httpx
import pytest

from secreview.github import upsert_pr_comment
from secreview.report import MARKER


class Api:
    """A fake GitHub REST API for issue comments."""

    def __init__(self, pages):
        self.pages = pages
        self.requests = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.requests.append((request.method, request.url.path, body))
        if request.method == "GET":
            page = int(request.url.params.get("page", "1"))
            return httpx.Response(200, json=self.pages[page - 1] if page <= len(self.pages) else [])
        return httpx.Response(201 if request.method == "POST" else 200, json={})

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler), base_url="https://api.github.com")

    def writes(self):
        return [request for request in self.requests if request[0] != "GET"]


def comment(comment_id, body, user_type="Bot"):
    return {"id": comment_id, "body": body, "user": {"type": user_type}}


def test_creates_a_comment_when_none_carries_the_marker():
    api = Api([[comment(1, "looks good", "User")]])

    upsert_pr_comment(api.client(), "o/r", 7, MARKER + "\nnew")

    assert api.writes() == [("POST", "/repos/o/r/issues/7/comments", {"body": MARKER + "\nnew"})]


def test_updates_the_existing_marker_comment():
    api = Api([[comment(1, "hi", "User"), comment(22, MARKER + "\nold")]])

    upsert_pr_comment(api.client(), "o/r", 7, MARKER + "\nnew")

    assert api.writes() == [("PATCH", "/repos/o/r/issues/comments/22", {"body": MARKER + "\nnew"})]


def test_finds_the_marker_comment_on_a_later_page():
    api = Api([[comment(i, "noise", "User") for i in range(100)], [comment(500, MARKER + "\nold")]])

    upsert_pr_comment(api.client(), "o/r", 7, MARKER + "\nnew")

    assert api.writes() == [("PATCH", "/repos/o/r/issues/comments/500", {"body": MARKER + "\nnew"})]


def test_ignores_a_marker_comment_written_by_a_person():
    api = Api([[comment(9, MARKER + "\nfake", "User")]])

    upsert_pr_comment(api.client(), "o/r", 7, MARKER + "\nnew")

    assert api.writes() == [("POST", "/repos/o/r/issues/7/comments", {"body": MARKER + "\nnew"})]


def test_api_failure_is_raised():
    client = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(403, json={"message": "forbidden"})),
        base_url="https://api.github.com",
    )

    with pytest.raises(httpx.HTTPStatusError):
        upsert_pr_comment(client, "o/r", 7, MARKER)
