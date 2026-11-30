import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest


def git(*args) -> str:
    """Runs git and returns its trimmed stdout."""
    result = subprocess.run(
        ["git", *map(str, args)], check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


@dataclass(frozen=True)
class Repo:
    path: Path
    base: str
    head: str


@pytest.fixture
def tmp_repo(tmp_path) -> Repo:
    """A repository with two commits: base, then head."""
    path = tmp_path / "repo"
    git("init", "-q", "-b", "main", path)
    git("-C", path, "config", "user.email", "test@example.com")
    git("-C", path, "config", "user.name", "Test")
    (path / "a.txt").write_text("one\n")
    git("-C", path, "add", ".")
    git("-C", path, "commit", "-q", "-m", "base")
    base = git("-C", path, "rev-parse", "HEAD")
    (path / "a.txt").write_text("two\n")
    git("-C", path, "commit", "-q", "-am", "head")
    head = git("-C", path, "rev-parse", "HEAD")
    return Repo(path, base, head)
