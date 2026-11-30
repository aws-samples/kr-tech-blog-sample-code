import re

from secreview.report import COMMENT_LIMIT, MARKER, render_comment, to_sarif
from secreview.results import Finding, ScanResult

URL = "https://github.com/o/r/actions/runs/1"


def finding(severity="high", title="SQL injection in search", path="sample-app/app.py", line=42, **extra):
    fields = dict(
        id="f1", severity=severity, title=title, path=path, line=line,
        description="User input reaches the query.", remediation="Use bound parameters.",
    )
    return Finding(**(fields | extra))


def result(findings, coverage="파일 3개 검토"):
    return ScanResult("completed", "", tuple(findings), coverage)


def render(scan_result, fail_on="high"):
    return render_comment(scan_result, fail_on=fail_on, model="openai.gpt-5.6-sol", run_url=URL)


def test_incomplete_comment_says_so_and_never_claims_clean():
    body = render(ScanResult("incomplete", "모델 거부", (), ""))

    assert body.startswith(MARKER)
    assert "스캔 미완료" in body
    assert "모델 거부" in body
    assert "발견 없음" not in body


def test_clean_comment_states_threshold_and_coverage():
    body = render(result([]))

    assert body.startswith(MARKER)
    assert "임계값(`high`) 이상 발견 없음" in body
    assert "파일 3개 검토" in body


def test_findings_below_the_threshold_are_listed_but_do_not_block():
    body = render(result([finding("low", title="Verbose error message")]))

    assert "임계값(`high`) 이상 발견 없음" in body
    assert "Verbose error message" in body


def test_blocking_findings_are_counted():
    body = render(result([finding("critical"), finding("high"), finding("low")]))

    assert "임계값(`high`) 이상 발견 2건" in body
    assert "발견 없음" not in body


def test_findings_are_listed_most_severe_first_with_location():
    low = finding("low", title="Verbose error message", path="sample-app/app.py", line=7)
    critical = finding("critical", title="Command injection in ping", path="sample-app/app.py", line=42)

    body = render(result([low, critical]))

    assert body.index("Command injection in ping") < body.index("Verbose error message")
    assert "`sample-app/app.py:42`" in body
    assert "`sample-app/app.py:7`" in body


def test_location_without_a_line_shows_only_the_path():
    body = render(result([finding(line=None)]))

    assert "`sample-app/app.py`" in body
    assert "app.py:None" not in body


def test_untrusted_text_cannot_mention_people_or_inject_html():
    body = render(result([finding(title="@octocat <img src=x>", description="ping @team | <script>")]))

    assert "@octocat" not in body
    assert "@team" not in body
    assert "<img" not in body
    assert "<script>" not in body


def test_untrusted_path_cannot_break_out_of_its_code_span():
    body = render(result([finding(path="a`b.py @octocat")]))

    assert "@octocat" not in body
    assert "a`b.py" not in body


def test_many_findings_stay_under_the_limit_and_say_how_many_were_omitted():
    body = render(result([finding(id=f"f{i}", title=f"Finding number {i}") for i in range(2000)]))

    assert len(body) <= COMMENT_LIMIT
    assert "생략" in body
    assert "임계값(`high`) 이상 발견 2000건" in body


def test_comment_links_the_run_and_names_the_model():
    body = render(result([]))

    assert URL in body
    assert "openai.gpt-5.6-sol" in body


def test_sarif_has_one_result_per_finding_with_level_and_location():
    doc = to_sarif([finding("high"), finding("medium", line=None), finding("low")])

    assert doc["version"] == "2.1.0"
    run = doc["runs"][0]
    assert run["tool"]["driver"]["name"] == "Codex Security (BMA)"
    high, medium, low = run["results"]
    assert (high["level"], medium["level"], low["level"]) == ("error", "warning", "note")
    location = high["locations"][0]["physicalLocation"]
    assert location["artifactLocation"]["uri"] == "sample-app/app.py"
    assert location["region"] == {"startLine": 42}
    assert "region" not in medium["locations"][0]["physicalLocation"]
    assert high["message"]["text"]


def test_untrusted_path_cannot_leave_its_table_row():
    body = render(result([finding(path="a.py\n\n<img src=x> [click](https://evil.example) | x")]))

    row = next(line for line in body.splitlines() if line.startswith("| 높음"))
    assert "a.py" in row and "evil.example" in row
    assert "<img" not in body
    assert len(re.findall(r"(?<!\\)\|", row)) == 4  # only the cell separators are unescaped


def detail_of(body: str) -> str:
    """The <details> block of the first finding."""
    return body[body.index("<details>") : body.index("</details>")]


def test_inline_code_keeps_its_characters():
    body = render(result([finding(description="Guard with `if (a < b && c > d)` first.")]))

    assert "`if (a < b && c > d)`" in body


def test_html_outside_code_is_escaped_while_code_is_left_alone():
    body = render(result([finding(description="<img src=x> breaks, `<b>` is the tag.")]))

    assert "&lt;img src=x&gt;" in body
    assert "`<b>`" in body


def test_links_and_images_in_finding_text_are_not_rendered():
    text = "see [click](https://evil.example/a) ![x](https://evil.example/a.png) https://evil.example/b www.evil.example"
    body = render(result([finding(description=text, remediation=text)]))

    detail = detail_of(body)
    assert not re.search(r"(?<!\\)\]\(", detail)  # every link bracket is escaped
    assert "https://evil.example" not in detail
    assert "www.evil.example" not in detail
    assert "evil" in detail  # still readable, just not a link


def test_a_code_fence_cut_by_truncation_is_closed():
    long_block = "Example:\n```python\n" + "x = 1\n" * 1000
    body = render(result([finding(description=long_block), finding(id="f2", title="Second finding")]))

    assert body.count("```") % 2 == 0
    assert "Second finding" in body


def test_summary_escapes_html_even_inside_backticks():
    body = render(result([finding(title="`<img src=x>` in template")]))

    summary = next(line for line in body.splitlines() if line.startswith("<details><summary>"))
    assert "<img" not in summary
    assert "&lt;img src=x&gt;" in summary


def test_incomplete_reason_cannot_carry_a_link():
    body = render(ScanResult("incomplete", "see [here](https://evil.example) https://evil.example", (), ""))

    assert not re.search(r"(?<!\\)\]\(", body.split("---")[0])
    assert "https://evil.example" not in body


def test_footer_after_findings_is_its_own_markdown_block():
    body = render(result([finding()]))

    # A line that follows </details> without a blank line is not parsed as Markdown.
    assert "</details>\n\n---\n" in body
    assert body.rstrip().endswith(f"[실행 로그]({URL})")


def test_comment_text_has_no_middle_dot():
    for scan in (result([finding()]), result([]), ScanResult("incomplete", "사유", (), "")):
        assert "·" not in render(scan)
