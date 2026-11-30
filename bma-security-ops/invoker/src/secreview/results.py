"""Fetches what the scan VM published, checks it, and decides pass or fail."""

import json
import tarfile
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

from .transfer import redact_signed_urls

SEVERITIES = ("informational", "low", "medium", "high", "critical")


@dataclass(frozen=True)
class Finding:
    id: str
    severity: str
    title: str
    path: str
    line: int | None
    description: str
    remediation: str


@dataclass(frozen=True)
class ScanResult:
    status: str  # "completed" | "incomplete"
    reason: str  # empty when completed
    findings: tuple[Finding, ...]
    coverage_summary: str


def incomplete(reason: str) -> ScanResult:
    # The reason is shown in the PR comment, so a presigned URL in an error message is cut out.
    return ScanResult("incomplete", redact_signed_urls(reason), (), "")


def _is_safe(member: tarfile.TarInfo) -> bool:
    name = PurePosixPath(member.name)
    return (member.isfile() or member.isdir()) and not name.is_absolute() and ".." not in name.parts


def download_results(s3, bucket: str, run_id: str, dest: Path) -> Path | None:
    """Downloads `status.json` and the result archive of a run into `dest`."""
    prefix = f"runs/{run_id}"
    dest.mkdir(parents=True, exist_ok=True)
    try:
        s3.download_file(Bucket=bucket, Key=f"{prefix}/status.json", Filename=str(dest / "status.json"))
    except Exception:
        return None
    archive = dest / "results.tar.gz"
    try:
        s3.download_file(Bucket=bucket, Key=f"{prefix}/results.tar.gz", Filename=str(archive))
    except Exception:
        return dest
    try:
        with tarfile.open(archive) as tar:
            members = tar.getmembers()
            if not all(_is_safe(member) for member in members):
                return None
            tar.extractall(dest / "results", members=members, filter="data")
    except (tarfile.TarError, OSError):
        return None
    return dest


def _finding(raw: dict) -> Finding:
    locations = raw.get("locations") or [{}]
    severity = (raw.get("severity") or {}).get("level")
    line = locations[0].get("startLine")
    # The line ends up in a PR comment; anything but a plain positive number is dropped.
    if type(line) is not int or line < 1:
        line = None
    return Finding(
        id=str(raw.get("findingId", "")),
        # An unknown level must not read as harmless.
        severity=severity if severity in SEVERITIES else "high",
        title=str(raw.get("title", "")),
        path=str(locations[0].get("path", "")),
        line=line,
        description=str(raw.get("summary", "")),
        remediation=str(raw.get("remediation", "")),
    )


def load_result(run_dir: Path | None, outcome, base_sha: str, head_sha: str) -> ScanResult:
    """Builds the result of a run from the session outcome and the published files."""
    if outcome.turn_status != "completed":
        detail = f": {outcome.detail}" if outcome.detail else ""
        return incomplete(f"세션이 끝나지 않았습니다({outcome.turn_status}){detail}")
    if run_dir is None:
        return incomplete("스캔 결과를 받지 못했습니다")
    try:
        status = json.loads((run_dir / "status.json").read_text())
        if status.get("status") != "completed":
            return incomplete(f"스캔 환경이 실패를 보고했습니다: {status.get('reason', '사유 없음')}")
        documents = {}
        for name in ("findings.json", "scan-manifest.json"):
            path = run_dir / "results" / name
            if not path.is_file():
                return incomplete(f"결과에 {name}이 없습니다")
            documents[name] = json.loads(path.read_text())
        scan = documents["scan-manifest.json"]["scan"]
        target = scan["target"]
        if scan["status"] != "completed":
            return incomplete(f"스캔이 완료 상태가 아닙니다({scan['status']})")
        if (target["baseRevision"], target["headRevision"]) != (base_sha, head_sha):
            return incomplete("결과가 요청한 리비전의 것이 아닙니다")
        if documents["findings.json"]["scanId"] != scan["id"]:
            return incomplete("findings.json이 이 스캔의 것이 아닙니다")
        raw_findings = documents["findings.json"]["findings"]
        if not isinstance(raw_findings, list):
            return incomplete("findings.json의 형식이 올바르지 않습니다")
        findings = tuple(_finding(raw) for raw in raw_findings)
        return ScanResult("completed", "", findings, str(scan.get("scope", {}).get("summary", "")))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        return incomplete(f"결과를 읽을 수 없습니다({type(error).__name__})")


def exit_code(result: ScanResult, fail_on: str) -> int:
    """0 passes, 1 means a finding at or above `fail_on`, 2 means the scan did not finish."""
    if fail_on != "none" and fail_on not in SEVERITIES:
        raise ValueError(f"fail_on must be 'none' or one of {SEVERITIES}: {fail_on!r}")
    if result.status != "completed":
        return 2
    if fail_on == "none":
        return 0
    threshold = SEVERITIES.index(fail_on)
    return int(any(SEVERITIES.index(finding.severity) >= threshold for finding in result.findings))


def save_result(result: ScanResult, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(result), ensure_ascii=False, indent=2))


def read_result(path: Path) -> ScanResult:
    """Reads a saved result. A missing or unreadable file is an incomplete scan."""
    try:
        data = json.loads(path.read_text())
        findings = tuple(Finding(**finding) for finding in data["findings"])
        return ScanResult(data["status"], data["reason"], findings, data["coverage_summary"])
    except (OSError, ValueError, KeyError, TypeError):
        return incomplete("스캔 단계가 결과 파일을 만들지 못했습니다")
