"""Packs the source of a change set and hands the scan VM presigned URLs for it."""

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

RUN_ID_PATTERN = r"^[A-Za-z0-9._-]{1,64}$"
BASE_REF = "refs/secreview/base"
HEAD_REF = "refs/secreview/head"
# Any URL with a query string: boto3 signs with `X-Amz-Signature=` or `Signature=`.
_SIGNED_URL = re.compile(r"""https?://[^\s"'?]+\?[^\s"']*""")


def redact_signed_urls(text: str) -> str:
    """Cuts presigned URLs out of text that people will read."""
    return _SIGNED_URL.sub("(서명된 URL 생략)", text)


@dataclass(frozen=True)
class RunUrls:
    run_id: str
    source_get: str  # runs/<run_id>/source.bundle
    results_put: str  # runs/<run_id>/results.tar.gz
    status_put: str  # runs/<run_id>/status.json


def _git(repo_dir: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo_dir), *args], check=True, capture_output=True)


def make_bundle(repo_dir: Path, base_sha: str, head_sha: str, out: Path) -> Path:
    """Writes a git bundle that holds both revisions under refs/secreview/."""
    try:
        _git(repo_dir, "update-ref", BASE_REF, base_sha)
        _git(repo_dir, "update-ref", HEAD_REF, head_sha)
        _git(repo_dir, "bundle", "create", str(out), BASE_REF, HEAD_REF)
    finally:
        for ref in (BASE_REF, HEAD_REF):
            subprocess.run(
                ["git", "-C", str(repo_dir), "update-ref", "-d", ref], capture_output=True
            )
    return out


def upload_and_presign(s3, bucket: str, run_id: str, bundle: Path, expires: int = 3600) -> RunUrls:
    """Uploads the bundle and returns the three URLs the scan VM may use."""
    if not re.fullmatch(RUN_ID_PATTERN, run_id):
        raise ValueError(f"run_id must match {RUN_ID_PATTERN}: {run_id!r}")
    prefix = f"runs/{run_id}"
    s3.upload_file(Filename=str(bundle), Bucket=bucket, Key=f"{prefix}/source.bundle")

    def presign(method: str, name: str) -> str:
        return s3.generate_presigned_url(
            ClientMethod=method,
            Params={"Bucket": bucket, "Key": f"{prefix}/{name}"},
            ExpiresIn=expires,
        )

    return RunUrls(
        run_id=run_id,
        source_get=presign("get_object", "source.bundle"),
        results_put=presign("put_object", "results.tar.gz"),
        status_put=presign("put_object", "status.json"),
    )
