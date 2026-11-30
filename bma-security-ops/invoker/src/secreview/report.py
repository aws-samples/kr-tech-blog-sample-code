"""Turns a scan result into a pull request comment and a SARIF document."""

import re
from collections.abc import Sequence

from .results import SEVERITIES, Finding, ScanResult

MARKER = "<!-- bma-codex-security-review -->"
COMMENT_LIMIT = 65536
_RESERVED = 1500  # room for the footer and the "omitted" line
_LABELS = {
    "critical": "치명적",
    "high": "높음",
    "medium": "보통",
    "low": "낮음",
    "informational": "정보",
}
_SARIF_LEVELS = {"critical": "error", "high": "error", "medium": "warning"}


_CODE = re.compile(r"(```.*?```|`[^`\n]+`)", re.DOTALL)


def _plain(value: str, limit: int) -> str:
    """Text for an HTML context: nothing is interpreted, not even inside backticks."""
    value = value[:limit].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return value.replace("@", "@\u200b")


def _prose(value: str) -> str:
    """Markdown outside code: no HTML, no mentions, no links, no images."""
    value = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    value = value.replace("@", "@\u200b")
    value = value.replace("[", "\\[").replace("]", "\\]")
    # Bare URLs would be auto-linked; a zero-width space keeps them readable but inert.
    return value.replace("://", ":\u200b//").replace("www.", "www\u200b.")


def _text(value: str, limit: int) -> str:
    """Finding text comes from a model that read untrusted code."""
    value = value[:limit]
    if value.count("```") % 2:
        value += "\n```"
    parts = _CODE.split(value)
    return "".join(part if index % 2 else _prose(part) for index, part in enumerate(parts))


def _cell(value: str, limit: int) -> str:
    """One table cell: a single line with no cell separators."""
    return " ".join(_text(value, limit).replace("|", "\\|").split())


def _location(finding: Finding) -> str:
    # One line, inside one code span, inside one table cell.
    path = " ".join(_plain(finding.path, 300).replace("|", "\\|").split()).replace("`", "'")
    return f"`{path}:{finding.line}`" if finding.line is not None else f"`{path}`"


def _row(finding: Finding) -> str:
    return f"| {_LABELS[finding.severity]} | {_cell(finding.title, 200)} | {_location(finding)} |"


def _detail(finding: Finding) -> str:
    summary = " ".join(_plain(finding.title, 200).split())
    return (
        f"<details><summary>{_LABELS[finding.severity]}: {summary}</summary>\n\n"
        f"{_location(finding)}\n\n{_text(finding.description, 1500)}\n\n"
        f"**조치**: {_text(finding.remediation, 1500)}\n\n</details>"
    )


def _headline(result: ScanResult, fail_on: str) -> str:
    if fail_on == "none":
        return f"발견 {len(result.findings)}건 (머지 차단 기준 없음)"
    threshold = SEVERITIES.index(fail_on)
    blocking = sum(SEVERITIES.index(finding.severity) >= threshold for finding in result.findings)
    if blocking:
        return f"임계값(`{fail_on}`) 이상 발견 {blocking}건"
    return f"임계값(`{fail_on}`) 이상 발견 없음"


def render_comment(result: ScanResult, *, fail_on: str, model: str, run_url: str) -> str:
    # The blank line matters: text right after a closing HTML tag is not parsed as Markdown.
    footer = (
        f"\n\n---\nAmazon Bedrock Managed Agents에서 Codex Security로 스캔, 모델 `{model}`, "
        f"[실행 로그]({run_url})"
    )
    if result.status != "completed":
        return "\n".join(
            [
                MARKER,
                "## Codex Security 보안 리뷰: 스캔 미완료",
                "",
                "이 변경의 보안 리뷰가 끝나지 않았습니다. 취약점이 없다는 뜻이 아닙니다.",
                "",
                f"사유: {_text(result.reason, 1000)}",
                footer,
            ]
        )

    head = [MARKER, f"## Codex Security 보안 리뷰: {_headline(result, fail_on)}", ""]
    if result.coverage_summary:
        head += [f"검토 범위: {_text(result.coverage_summary, 1000)}", ""]

    ordered = sorted(result.findings, key=lambda f: SEVERITIES.index(f.severity), reverse=True)
    rows, details = [], []
    used = len("\n".join(head)) + len(footer) + _RESERVED
    for finding in ordered:
        row, detail = _row(finding), _detail(finding)
        if used + len(row) + len(detail) + 2 > COMMENT_LIMIT:
            break
        rows.append(row)
        details.append(detail)
        used += len(row) + len(detail) + 2

    body = head
    if rows:
        body += ["| 심각도 | 제목 | 위치 |", "| --- | --- | --- |", *rows, "", *details]
    omitted = len(ordered) - len(rows)
    if omitted:
        body += ["", f"나머지 {omitted}건은 길이 제한으로 생략했습니다. 전체 결과는 실행 로그에서 확인하세요."]
    return "\n".join(body) + footer


def to_sarif(findings: Sequence[Finding]) -> dict:
    """A minimal SARIF 2.1.0 document for GitHub code scanning."""
    results = []
    for finding in findings:
        physical = {"artifactLocation": {"uri": finding.path}}
        if finding.line is not None:
            physical["region"] = {"startLine": finding.line}
        results.append(
            {
                "ruleId": finding.id,
                "level": _SARIF_LEVELS.get(finding.severity, "note"),
                "message": {"text": f"{finding.title}\n\n{finding.description}".strip()},
                "locations": [{"physicalLocation": physical}],
            }
        )
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [{"tool": {"driver": {"name": "Codex Security (BMA)"}}, "results": results}],
    }
