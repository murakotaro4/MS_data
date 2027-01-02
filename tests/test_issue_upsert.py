"""issue_upsert（Issue 検索・作成・追記・重複収束）の共通テスト。"""

import json

import pytest

from ms_data.gh import issue_upsert
from ms_data.gh.issue_upsert import LabelSpec

REPO = "owner/repo"
LABEL = "pipeline-failure"
TITLE = "[pipeline-failure] data update"
ISSUES_ENDPOINT = f"repos/{REPO}/issues?state=open&labels={LABEL}&per_page=100"


def _issue(
    number: int,
    *,
    state: str = "open",
    title: str = TITLE,
    labels: tuple[str, ...] = (LABEL,),
    body: str = "",
) -> dict:
    return {
        "number": number,
        "state": state,
        "title": title,
        "labels": [{"name": name} for name in labels],
        "body": body,
    }


def _upsert_runner(issue_lists: list[list[dict]], *, created_number: int = 8):
    calls: list[list[str]] = []
    list_index = 0

    def runner(cmd: list[str]) -> str:
        nonlocal list_index
        calls.append(cmd)
        endpoint = cmd[2] if len(cmd) > 2 else ""
        if endpoint == ISSUES_ENDPOINT:
            payload = issue_lists[min(list_index, len(issue_lists) - 1)]
            list_index += 1
            return json.dumps(payload)
        if cmd[:3] == ["gh", "api", f"repos/{REPO}/issues"] and "-X" in cmd:
            return json.dumps({"number": created_number})
        if cmd[:2] == ["gh", "api"]:
            return json.dumps({"id": 99})
        raise AssertionError(f"unexpected command: {cmd}")

    return runner, calls


def _comment_bodies(calls: list[list[str]], issue_number: int) -> list[str]:
    prefix = ["gh", "api", f"repos/{REPO}/issues/{issue_number}/comments", "-X"]
    return [cmd[-1] for cmd in calls if cmd[:4] == prefix]


def _assert_duplicate_closed(
    calls: list[list[str]], *, canonical: int, duplicate: int, subject: str
) -> None:
    assert any(
        f"Issue #{canonical} を正本として{subject}を集約" in body
        for body in _comment_bodies(calls, duplicate)
    )
    assert [
        "gh",
        "api",
        f"repos/{REPO}/issues/{duplicate}",
        "-X",
        "PATCH",
        "-f",
        "state=closed",
        "-f",
        "state_reason=not_planned",
    ] in calls


def test_ensure_labels_runs_gh_label_create_for_each_spec():
    calls: list[list[str]] = []
    specs = [
        LabelSpec(
            "pipeline-failure", "Automatic pipeline failure notification", "B60205"
        ),
        LabelSpec("official-overrides", "Override tracking", "5319E7"),
    ]

    issue_upsert.ensure_labels(REPO, specs, runner=lambda cmd: calls.append(cmd) or "")

    assert calls == [
        [
            "gh",
            "label",
            "create",
            spec.name,
            "--repo",
            REPO,
            "--description",
            spec.description,
            "--color",
            spec.color,
            "--force",
        ]
        for spec in specs
    ]


def test_find_open_issue_prefers_exact_open_title_and_label():
    issues = [_issue(1, state="closed"), _issue(2, state="open")]

    issue = issue_upsert.find_open_issue(issues, title=TITLE, label=LABEL)

    assert issue is not None
    assert issue["number"] == 2


def test_find_open_issue_returns_none_without_open_match():
    assert (
        issue_upsert.find_open_issue(
            [_issue(1, state="closed")], title=TITLE, label=LABEL
        )
        is None
    )


def test_resolve_issue_creation_race_selects_lowest_number():
    issues = [_issue(8, body="run 8 failure"), _issue(7, body="run 7 failure")]

    resolution = issue_upsert.resolve_issue_creation_race(
        issues, title=TITLE, created_number=8, label=LABEL
    )
    assert resolution is not None
    assert resolution.canonical_number == 7
    assert [(item.number, item.body) for item in resolution.duplicates] == [
        (8, "run 8 failure")
    ]

    canonical_resolution = issue_upsert.resolve_issue_creation_race(
        issues, title=TITLE, created_number=7, label=LABEL
    )
    assert canonical_resolution is not None
    assert canonical_resolution.canonical_number == 7
    assert [item.number for item in canonical_resolution.duplicates] == [8]


def _upsert(runner, *, body: str = "body", subject: str = "失敗情報", **extra):
    return issue_upsert.upsert_issue(
        repo=REPO,
        title=TITLE,
        body=body,
        label=LABEL,
        subject=subject,
        runner=runner,
        **extra,
    )


def test_upsert_issue_comments_on_existing_open_issue():
    runner, calls = _upsert_runner([[_issue(7)]])

    assert _upsert(runner, body="new failure body") == ("commented", 7)
    assert calls[0] == ["gh", "api", ISSUES_ENDPOINT, "--paginate"]
    assert calls[1][:4] == ["gh", "api", f"repos/{REPO}/issues/7/comments", "-X"]
    assert "body=new failure body" in calls[1]


@pytest.mark.parametrize(
    "existing_issues",
    [
        pytest.param([], id="no-open-issues"),
        pytest.param([_issue(7, state="closed")], id="closed-issue-ignored"),
    ],
)
def test_upsert_issue_creates_new_issue_and_ignores_closed(existing_issues):
    runner, calls = _upsert_runner([existing_issues, [_issue(8)]], created_number=8)

    result = _upsert(runner, body="initial body", extra_labels=("extra-label",))

    assert result == ("created", 8)
    create_call = calls[1]
    assert create_call[:4] == ["gh", "api", f"repos/{REPO}/issues", "-X"]
    assert f"title={TITLE}" in create_call
    assert f"labels[]={LABEL}" in create_call
    assert "labels[]=extra-label" in create_call


def test_upsert_issue_skips_comment_when_should_comment_returns_false():
    runner, calls = _upsert_runner([[_issue(7)]])

    result = _upsert(
        runner,
        body="unused body",
        subject="期限情報",
        should_comment=lambda _existing: False,
    )

    assert result == ("skipped", 7)
    assert _comment_bodies(calls, 7) == []


def test_upsert_issue_aggregates_and_closes_existing_open_duplicates():
    # 一覧が番号順でなくても最小番号 (#7) を正本として残りを閉じる
    runner, calls = _upsert_runner(
        [
            [
                _issue(8, body="duplicate run 8 failure"),
                _issue(7, body="canonical previous failure"),
                _issue(9, body="duplicate run 9 failure"),
            ]
        ]
    )

    result = _upsert(
        runner, body="run_url: https://github.com/owner/repo/actions/runs/123"
    )

    assert result == ("deduplicated", 7)
    assert not any(cmd[:3] == ["gh", "api", f"repos/{REPO}/issues"] for cmd in calls)

    canonical_comments = _comment_bodies(calls, 7)
    assert len(canonical_comments) == 3
    assert any(
        "run_url: https://github.com/owner/repo/actions/runs/123" in body
        for body in canonical_comments
    )
    for duplicate_number in (8, 9):
        assert any(
            f"Issue #{duplicate_number} から失敗情報を集約" in body
            for body in canonical_comments
        )
        _assert_duplicate_closed(
            calls, canonical=7, duplicate=duplicate_number, subject="失敗情報"
        )


@pytest.mark.parametrize(
    ("created_number", "after_create", "expected_duplicates", "expected_snippet"),
    [
        pytest.param(
            8,
            [_issue(7, body="run 7 failure"), _issue(8, body="run 8 failure")],
            (8,),
            "run 8 failure",
            id="created-loses-race",
        ),
        pytest.param(
            7,
            [
                _issue(7, body="canonical run failure"),
                _issue(8, body="duplicate run 8 failure"),
                _issue(9, body="duplicate run 9 failure"),
            ],
            (8, 9),
            "duplicate run 8 failure",
            id="created-wins-race-closes-higher-duplicates",
        ),
    ],
)
def test_upsert_issue_creation_race_converges_to_lowest_number(
    created_number, after_create, expected_duplicates, expected_snippet
):
    runner, calls = _upsert_runner([[], after_create], created_number=created_number)

    assert _upsert(runner, body="new body") == ("deduplicated", 7)
    canonical_comments = _comment_bodies(calls, 7)
    assert len(canonical_comments) == len(expected_duplicates)
    assert any(expected_snippet in body for body in canonical_comments)
    for duplicate_number in expected_duplicates:
        assert any(
            f"Issue #{duplicate_number} から失敗情報を集約" in body
            for body in canonical_comments
        )
        _assert_duplicate_closed(
            calls, canonical=7, duplicate=duplicate_number, subject="失敗情報"
        )
