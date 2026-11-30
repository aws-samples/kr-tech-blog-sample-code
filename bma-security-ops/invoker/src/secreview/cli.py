"""Command line entry point: `secreview scan` runs a review, `secreview report-github` reports it."""

import argparse
import json
import os
import secrets
import signal
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .github import upsert_pr_comment
from .report import render_comment, to_sarif
from .results import (
    SEVERITIES,
    ScanResult,
    download_results,
    exit_code,
    incomplete,
    load_result,
    read_result,
    save_result,
)
from .session import build_input, make_client, run_session
from .transfer import make_bundle, upload_and_presign

REQUIRED_ENV = ("AWS_REGION", "SCAN_BUCKET", "BMA_RUNTIME_ARN", "BMA_SESSION_ROLE_ARN", "BMA_MODEL_ID")
EXIT_USAGE = 64
EXIT_REPORT_FAILED = 3
URL_GRACE_SECONDS = 300


def _s3_client(region: str):
    import boto3

    return boto3.client("s3", region_name=region)


def _run_scan(args: argparse.Namespace, out: Path) -> ScanResult:
    env = os.environ
    s3 = _s3_client(env["AWS_REGION"])
    client = make_client(env["AWS_REGION"])
    with tempfile.TemporaryDirectory() as tmp:
        bundle = make_bundle(Path(args.repo_dir), args.base, args.head, Path(tmp) / "source.bundle")
        for attempt in range(args.retries + 1):
            # Each attempt gets its own objects, so a late upload cannot pass for this attempt's result.
            run_id = args.run_id if attempt == 0 else f"{args.run_id}-r{attempt}"
            urls = upload_and_presign(
                s3, env["SCAN_BUCKET"], run_id, bundle, expires=args.timeout + URL_GRACE_SECONDS
            )
            outcome = run_session(
                client,
                model=env["BMA_MODEL_ID"],
                runtime_arn=env["BMA_RUNTIME_ARN"],
                role_arn=env["BMA_SESSION_ROLE_ARN"],
                input_text=build_input(urls, args.base, args.head),
                timeout_s=args.timeout,
                log=lambda line: print(f"[agent] {line}", flush=True),
            )
            run_dir = download_results(s3, env["SCAN_BUCKET"], run_id, out / "runs" / run_id)
            result = load_result(run_dir, outcome, args.base, args.head)
            if result.status == "completed":
                break
    return result


@contextmanager
def _workflow_commands_stopped():
    """Keeps GitHub Actions from acting on `::command::` text in the agent's lines."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        yield
        return
    token = secrets.token_hex(16)
    print(f"::stop-commands::{token}", flush=True)
    try:
        yield
    finally:
        print(f"::{token}::", flush=True)


def _scan(args: argparse.Namespace) -> int:
    """Runs the scan and writes `<out>/result.json`."""
    missing = [name for name in REQUIRED_ENV if not os.environ.get(name)]
    if missing:
        print(f"missing environment variables: {', '.join(missing)}", file=sys.stderr)
        return EXIT_USAGE
    out = Path(args.out)
    try:
        with _workflow_commands_stopped():
            result = _run_scan(args, out)
    except Exception as error:
        result = incomplete(f"스캔을 시작하지 못했습니다({type(error).__name__}: {error})")
    save_result(result, out / "result.json")
    print(f"scan {result.status}: {len(result.findings)} findings {result.reason}".rstrip())
    return 0


def _github_client(token: str):
    import httpx

    return httpx.Client(
        base_url=os.environ.get("GITHUB_API_URL", "https://api.github.com"),
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        timeout=30,
    )


def _report_github(args: argparse.Namespace) -> int:
    """Posts the review comment, writes SARIF for a completed scan, and returns the check result."""
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        print("missing environment variable: GITHUB_TOKEN", file=sys.stderr)
        return EXIT_USAGE
    result = read_result(Path(args.result))
    code = exit_code(result, args.fail_on)
    if result.status == "completed":
        sarif = Path(args.sarif_out)
        sarif.parent.mkdir(parents=True, exist_ok=True)
        sarif.write_text(json.dumps(to_sarif(result.findings), ensure_ascii=False))
    body = render_comment(result, fail_on=args.fail_on, model=args.model, run_url=args.run_url)
    try:
        with _github_client(token) as http:
            upsert_pr_comment(http, args.repo, args.pr, body)
    except Exception as error:
        print(f"could not post the review comment: {type(error).__name__}: {error}", file=sys.stderr)
        return code or EXIT_REPORT_FAILED
    return code


def _interrupt(signum, frame):
    raise KeyboardInterrupt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="secreview", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    scan = commands.add_parser("scan", help="review a change set in a Bedrock Managed Agents session")
    scan.add_argument("--repo-dir", required=True, help="checkout with full history")
    scan.add_argument("--base", required=True, help="base revision of the change set")
    scan.add_argument("--head", required=True, help="head revision of the change set")
    scan.add_argument("--run-id", required=True, help="unique ID of this CI run")
    scan.add_argument("--out", required=True, help="directory for result.json and downloaded results")
    scan.add_argument("--timeout", type=int, default=1200, help="seconds to wait for one session")
    scan.add_argument("--retries", type=int, default=0, help="extra sessions after an incomplete scan")
    scan.set_defaults(run=_scan)

    report = commands.add_parser("report-github", help="report a scan result on a GitHub pull request")
    report.add_argument("--result", required=True, help="result.json written by `scan`")
    report.add_argument("--repo", required=True, help="owner/name")
    report.add_argument("--pr", required=True, type=int, help="pull request number")
    report.add_argument("--fail-on", default="high", choices=("none", *SEVERITIES))
    report.add_argument("--model", required=True, help="model ID shown in the comment")
    report.add_argument("--run-url", required=True, help="link to the CI run")
    report.add_argument("--sarif-out", required=True, help="where to write the SARIF file")
    report.set_defaults(run=_report_github)

    args = parser.parse_args(argv)
    # A cancelled CI job sends SIGTERM; treat it like Ctrl-C so the session is deleted.
    signal.signal(signal.SIGTERM, _interrupt)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
