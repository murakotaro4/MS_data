"""auto_review_pr の純関数ヘルパー（日時・指摘抽出・再開候補選定）の異常系テスト。"""

import pytest

from ms_data.gh.review import auto_review_pr as mod

from auto_review_helpers import auto_update_pr, codex_finding, stop_comment

SHA = "a" * 40


def test_later_iso8601_returns_latest_and_falls_back_to_text():
    assert mod.later_iso8601("2026-05-31T01:00:00Z", "2026-05-31T02:00:00Z") == (
        "2026-05-31T02:00:00Z"
    )
    # 解釈できない値のみなら最初の非空文字列、全て空なら空文字
    assert mod.later_iso8601("", "  not-a-date ") == "not-a-date"
    assert mod.later_iso8601("", " ") == ""


@pytest.mark.parametrize(
    "payload",
    [{}, {"commit": "x"}, {"commit": {}}, {"commit": {"committer": "x"}}],
)
def test_extract_commit_committer_date_returns_empty_for_malformed(payload):
    assert mod.extract_commit_committer_date(payload) == ""


def test_extract_codex_findings_keeps_url_only_when_string():
    with_url = codex_finding(
        SHA,
        id=1,
        path="a.py",
        line="bad",
        body="x",
        html_url="https://example.test/c/1",
    )
    bad_url = codex_finding(SHA, id=2, path="a.py", line="bad", body="x", html_url=123)
    resolved = codex_finding(SHA, id=3, path="a.py", line="bad", body="x")
    findings = mod.extract_codex_findings([with_url, bad_url, resolved], SHA, {"3"})
    assert findings == [
        {"path": "a.py", "line": None, "body": "x", "url": "https://example.test/c/1"},
        {"path": "a.py", "line": None, "body": "x"},
    ]


def _pr(**overrides):
    defaults = {
        "number": 1,
        "head_sha": SHA,
        "repo": "o/r",
        "body": "",
        "created_at": "2026-05-31T00:00:00Z",
    }
    defaults.update(overrides)
    return auto_update_pr(**defaults)


def _select(pr, comments):
    return mod.select_resume_candidates(
        pulls=[pr], comments_by_pr={"1": comments}, repo="o/r"
    )


def test_select_resume_candidates_accepts_baseline_case():
    assert len(_select(_pr(), [stop_comment("codex_no_response", SHA)])) == 1


@pytest.mark.parametrize(
    "pr",
    [
        _pr(login="someone"),
        _pr(head_ref="claude/x"),
        _pr(base_ref="develop"),
        _pr(repo="fork/r"),
        _pr(number=None),
        _pr(head_ref="data/auto-update-x"),
    ],
)
def test_select_resume_candidates_rejects_ineligible_pr(pr):
    assert _select(pr, [stop_comment("codex_no_response", SHA)]) == []


def test_select_resume_candidates_ignores_unusable_comments():
    other_author = stop_comment("codex_no_response", SHA, login="x")
    no_marker = {**stop_comment("codex_no_response", SHA), "body": "hello"}
    wrong_sha = stop_comment("codex_no_response", "b" * 40)
    assert _select(_pr(), [other_author, no_marker, wrong_sha]) == []
