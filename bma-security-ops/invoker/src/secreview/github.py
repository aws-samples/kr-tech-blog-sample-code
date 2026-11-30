"""GitHub-specific reporting: one review comment per pull request, updated in place."""

import httpx

from .report import MARKER


def upsert_pr_comment(http: httpx.Client, repo: str, pr_number: int, body: str) -> None:
    """Updates this tool's earlier comment on the pull request, or creates one."""
    page = 1
    while True:
        response = http.get(
            f"/repos/{repo}/issues/{pr_number}/comments", params={"per_page": 100, "page": page}
        )
        response.raise_for_status()
        comments = response.json()
        for comment in comments:
            if comment["user"]["type"] == "Bot" and comment["body"].startswith(MARKER):
                http.patch(
                    f"/repos/{repo}/issues/comments/{comment['id']}", json={"body": body}
                ).raise_for_status()
                return
        if len(comments) < 100:
            break
        page += 1
    http.post(f"/repos/{repo}/issues/{pr_number}/comments", json={"body": body}).raise_for_status()
