from types import SimpleNamespace

import pytest

from ms_data.gh.pr_payload import source_run_id_from_body
from ms_data.gh.review.argtypes import (
    GITHUB_ACTIONS_BOT,
    _bool_text,
    _int_or_none,
    _positive_int,
)
from ms_data.gh.review.auto_review_markers import (
    find_latest_bot_comment,
    recovered_marker,
    retry_marker,
    review_marker,
    stop_marker,
)
from ms_data.gh.review.auto_review_pr import (
    jst_report_date,
    later_iso8601,
    latest_force_push_created_at,
    resolve_target_pr,
    select_resume_candidates,
)
from ms_data.gh.review.auto_review_resume import _merge_and_notify
from ms_data.gh.review.auto_review_wait import build_auto_review_report
from ms_data.gh.review.review_threads import fetch_resolved_review_comment_ids

from auto_review_helpers import (
    HEAD_REF,
    HEAD_SHA,
    PAT_LOGIN,
    REPO,
    auto_update_pr,
    bot_comment,
    make_deps,
    pr_view_json,
    review_thread_node,
    review_threads_payload,
    stop_comment,
    thread_comments_payload,
)


def test_jst_report_date_uses_workflow_run_created_at():
    assert jst_report_date("2026-05-31T09:05:00Z") == "20260531"


def test_jst_report_date_naive_datetime_treated_as_utc():
    # tzinfo なしは UTC とみなす（09:05 UTC -> 18:05 JST で同日）
    assert jst_report_date("2026-05-31T09:05:00") == "20260531"
    # 16:00 UTC -> 翌日 01:00 JST
    assert jst_report_date("2026-05-31T16:00:00") == "20260601"


def test_resolve_target_pr_prefers_source_run_id_marker():
    result = resolve_target_pr(
        pulls=[
            auto_update_pr(
                number=97,
                created_at="2026-05-31T09:10:00Z",
                head_sha="abc",
                body="source_run_id:26709410162",
            ),
            auto_update_pr(
                number=96,
                created_at="2026-05-31T09:00:00Z",
                head_sha="old",
                body="",
            ),
        ],
        run_id="26709410162",
        run_created_at="2026-05-31T09:00:25Z",
    )

    assert result["skip"] == "false"
    assert result["pr"] == "97"
    assert result["resolved_by"] == "source_run_id_marker"


def test_resolve_target_pr_uses_legacy_exact_branch_only_without_marker():
    result = resolve_target_pr(
        pulls=[
            auto_update_pr(
                number=98,
                created_at="2026-05-31T09:10:00Z",
                head_sha="abc",
                body="",
            )
        ],
        run_id="1",
        run_created_at="2026-05-31T09:00:25Z",
    )

    assert result["skip"] == "false"
    assert result["pr"] == "98"
    assert result["resolved_by"] == "exact_branch_legacy_no_marker"


def test_resolve_target_pr_skips_when_no_match():
    result = resolve_target_pr(
        pulls=[],
        run_id="1",
        run_created_at="2026-05-31T09:00:25Z",
    )

    assert result["skip"] == "true"
    assert result["skip_reason"] == "no_target_pr"


def test_comment_markers_and_latest_bot_comment():
    marker = review_marker(HEAD_SHA)
    comments = [
        bot_comment(marker, comment_id=1, created_at="2026-05-31T09:00:00Z"),
        bot_comment(marker, comment_id=2, created_at="2026-05-31T09:01:00Z"),
    ]

    assert retry_marker(2, HEAD_SHA) == "<!-- auto-review retry:2 head_sha:abc123 -->"
    assert (
        stop_marker("codex_no_response", "123", HEAD_SHA)
        == "<!-- auto-review-stop reason:codex_no_response run_id:123 head_sha:abc123 -->"
    )
    assert find_latest_bot_comment(comments, marker, {GITHUB_ACTIONS_BOT})["id"] == 2


def test_find_latest_bot_comment_returns_none_without_match():
    assert (
        find_latest_bot_comment([], review_marker("abc"), {GITHUB_ACTIONS_BOT}) is None
    )


def test_find_latest_bot_comment_allows_pat_login_and_rejects_others():
    marker = review_marker(HEAD_SHA)
    comments = [
        bot_comment(
            marker,
            comment_id=1,
            login="someone-else",
            created_at="2026-05-31T09:00:00Z",
        ),
        bot_comment(
            marker,
            comment_id=2,
            login=PAT_LOGIN,
            created_at="2026-05-31T09:01:00Z",
        ),
    ]

    assert (
        find_latest_bot_comment(comments, marker, {GITHUB_ACTIONS_BOT, PAT_LOGIN})["id"]
        == 2
    )
    assert find_latest_bot_comment(comments, marker, {GITHUB_ACTIONS_BOT}) is None


def test_text_parsing_helpers():
    assert _positive_int("5", 3) == 5
    assert _positive_int("0", 3) == 3
    assert _positive_int("abc", 3) == 3
    assert _bool_text("TRUE") is True
    assert _bool_text("1") is True
    assert _bool_text("false") is False
    assert _bool_text("") is False
    assert _int_or_none(" 7 ") == 7
    assert _int_or_none("") is None
    assert _int_or_none("abc") is None


def _report_args(**overrides):
    values = {
        "report_date": "20260531",
        "run_id": "26709621743",
        "pr_number": "97",
        "head_ref": HEAD_REF,
        "head_sha": HEAD_SHA,
        "merge_ok": "true",
        "merged": "",
        "merge_outcome": "",
        "stop_reason": "none",
        "findings": "0",
        "review_complete": "true",
        "responded": "true",
        "attempts_used": "1",
        "max_attempts": "3",
        "attempt_timeout_seconds": "420",
        "poll_seconds": "30",
        "settle_seconds": "60",
        "response_attempt": "1",
        "response_seconds": "90",
        "trigger_comment_ids": "10",
        "first_trigger_created_at": "2026-05-31T10:00:00Z",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.mark.parametrize(
    ("overrides", "expected_top", "expected_review"),
    [
        pytest.param(
            {
                "merge_ok": "false",
                "merge_outcome": "skipped",
                "stop_reason": "no_response",
                "review_complete": "false",
                "responded": "false",
                "attempts_used": "3",
                "response_attempt": "",
                "response_seconds": "",
                "trigger_comment_ids": "10,11,12",
            },
            {
                "schema_version": "1",
                "status": "stopped",
                "stop_reason": "no_response",
            },
            {
                "responded": False,
                "attempts_used": 3,
                "trigger_comment_ids": ["10", "11", "12"],
            },
            id="no-response-stop",
        ),
        pytest.param(
            {
                "merge_ok": "false",
                "stop_reason": "disconnected",
                "trigger_comment_ids": "",
                "first_trigger_created_at": "2026-05-31T09:10:00Z",
                "responded": "false",
                "review_complete": "false",
            },
            {"status": "stopped", "stop_reason": "disconnected"},
            {
                "trigger_comment_ids": [],
                "first_trigger_created_at": "2026-05-31T09:10:00Z",
            },
            id="empty-trigger-comment-ids",
        ),
        pytest.param(
            {"merge_outcome": "failure"},
            {
                "status": "merge_failed",
                "stop_reason": "merge_failed",
                "merge_ok": True,
                "merged": False,
                "merge_outcome": "failure",
            },
            {},
            id="merge-failure",
        ),
        # merged の場合は入力の stop_reason によらず none になる
        pytest.param(
            {"merged": "true", "merge_outcome": "success", "stop_reason": "findings"},
            {"status": "merged", "stop_reason": "none", "merged": True},
            {},
            id="merged-overrides-stop-reason",
        ),
        pytest.param(
            {},
            {
                "status": "merge_ready",
                "stop_reason": "none",
                "merge_ok": True,
                "merged": False,
            },
            {},
            id="merge-ready",
        ),
    ],
)
def test_build_auto_review_report(overrides, expected_top, expected_review):
    report = build_auto_review_report(_report_args(**overrides))

    for key, value in expected_top.items():
        assert report[key] == value
    for key, value in expected_review.items():
        assert report["review"][key] == value


def _select_candidates(pulls, comments_by_pr, *, max_candidates: int = 5):
    return select_resume_candidates(
        pulls=pulls,
        comments_by_pr=comments_by_pr,
        repo=REPO,
        max_candidates=max_candidates,
    )


def test_select_resume_candidates_filters_reason_and_head_sha():
    pulls = [
        auto_update_pr(number=10, report_date="20260530", head_sha="sha10"),
        auto_update_pr(number=11, report_date="20260531", head_sha="sha11"),
        auto_update_pr(number=12, report_date="20260601", head_sha="sha12"),
        auto_update_pr(number=13, report_date="20260602", head_sha="sha13"),
        auto_update_pr(number=14, report_date="20260529", head_sha="sha14"),
    ]
    comments_by_pr = {
        "10": [stop_comment("codex_no_response", "sha10")],
        "11": [stop_comment("codex_findings", "sha11")],  # findings は除外
        "12": [stop_comment("codex_disconnected", "old-sha")],  # head_sha 不一致
        "13": [stop_comment("codex_disconnected", "sha13")],
        "14": [stop_comment("ci_approval_timeout", "sha14")],
    }

    selected = _select_candidates(pulls, comments_by_pr)

    assert [item["pr_number"] for item in selected] == ["13", "10", "14"]
    assert selected[0]["stop_reason"] == "codex_disconnected"
    assert selected[1]["stop_reason"] == "codex_no_response"
    assert selected[2]["stop_reason"] == "ci_approval_timeout"


def test_select_resume_candidates_rejects_third_party_stop_marker():
    pulls = [
        auto_update_pr(number=20, report_date="20260531", head_sha="sha20"),
        auto_update_pr(number=21, report_date="20260601", head_sha="sha21"),
    ]
    comments_by_pr = {
        "20": [stop_comment("codex_no_response", "sha20", login="attacker")],
        "21": [stop_comment("codex_disconnected", "sha21")],
    }

    selected = _select_candidates(pulls, comments_by_pr)

    assert [item["pr_number"] for item in selected] == ["21"]


def test_select_resume_candidates_uses_latest_stop_marker_only():
    pulls = [
        auto_update_pr(number=30, report_date="20260531", head_sha="sha30"),
        auto_update_pr(number=31, report_date="20260601", head_sha="sha31"),
    ]
    comments_by_pr = {
        "30": [
            stop_comment(
                "codex_no_response", "sha30", created_at="2026-05-31T10:00:00Z"
            ),
            stop_comment("codex_findings", "sha30", created_at="2026-05-31T12:00:00Z"),
        ],
        "31": [
            stop_comment("codex_findings", "sha31", created_at="2026-06-01T09:00:00Z"),
            stop_comment(
                "codex_disconnected", "sha31", created_at="2026-06-01T11:00:00Z"
            ),
        ],
    }

    selected = _select_candidates(pulls, comments_by_pr)

    # 30: 最新が findings → 除外 / 31: 最新が disconnected → 採用
    assert [item["pr_number"] for item in selected] == ["31"]
    assert selected[0]["stop_reason"] == "codex_disconnected"


def test_select_resume_candidates_orders_desc_and_respects_limit():
    pulls = [
        auto_update_pr(number=1, report_date="20260528", head_sha="a"),
        auto_update_pr(number=2, report_date="20260530", head_sha="b"),
        auto_update_pr(number=3, report_date="20260529", head_sha="c"),
    ]
    comments_by_pr = {
        "1": [stop_comment("codex_no_response", "a")],
        "2": [stop_comment("codex_no_response", "b")],
        "3": [stop_comment("codex_disconnected", "c")],
    }

    selected = _select_candidates(pulls, comments_by_pr, max_candidates=2)

    assert [item["pr_number"] for item in selected] == ["2", "3"]
    assert [item["report_date"] for item in selected] == ["20260530", "20260529"]


def test_merge_and_notify_raises_on_head_sha_mismatch(fake_gh):
    deps = make_deps(run_gh=lambda _: pr_view_json("OPEN", head_sha="new-sha"))
    with pytest.raises(RuntimeError, match="head_sha_mismatch"):
        _merge_and_notify(
            client=fake_gh,  # type: ignore[arg-type]
            pr_number="97",
            head_ref=HEAD_REF,
            evaluated_sha="old-sha",
            source_run_id="111",
            resume_run_id="555",
            deps=deps,
        )


def test_source_run_id_from_body_and_recovered_marker():
    assert (
        source_run_id_from_body("hello\nsource_run_id:26709410162\n") == "26709410162"
    )
    assert source_run_id_from_body("no marker") == ""
    assert (
        recovered_marker("555", "mergeoid", "111")
        == "<!-- auto-review-recovered run_id:555 merge_sha:mergeoid source_run_id:111 -->"
    )


def test_later_iso8601_picks_newer_timestamp():
    assert (
        later_iso8601("2026-05-31T09:10:00Z", "2026-05-31T15:00:00Z")
        == "2026-05-31T15:00:00Z"
    )
    assert (
        later_iso8601("2026-05-31T15:00:00Z", "2026-05-31T09:10:00Z")
        == "2026-05-31T15:00:00Z"
    )
    assert later_iso8601("2026-05-31T09:10:00Z", "") == "2026-05-31T09:10:00Z"


def test_latest_force_push_created_at_picks_newest_event():
    assert (
        latest_force_push_created_at(
            [
                {"event": "committed", "created_at": "2026-05-31T18:00:00Z"},
                {
                    "event": "head_ref_force_pushed",
                    "created_at": "2026-05-31T12:00:00Z",
                },
                {
                    "event": "head_ref_force_pushed",
                    "created_at": "2026-05-31T16:00:00Z",
                },
            ]
        )
        == "2026-05-31T16:00:00Z"
    )
    assert latest_force_push_created_at([]) == ""


def test_fetch_resolved_review_comment_ids_paginates_threads_and_comments():
    queries: list[str] = []

    def graphql(query: str):
        queries.append(query)
        if "reviewThreads" in query:
            if "after:" in query:
                assert 'after:"thread-cursor"' in query
                return review_threads_payload(
                    [
                        review_thread_node(
                            "thread-2",
                            [31],
                            resolved=True,
                            has_next_comments=True,
                            comment_cursor="comment-cursor",
                        )
                    ]
                )
            return review_threads_payload(
                [
                    review_thread_node("thread-1", [11, 12], resolved=True),
                    review_thread_node(
                        "thread-unresolved",
                        [21],
                        resolved=False,
                        has_next_comments=True,
                        comment_cursor="skip-me",
                    ),
                ],
                has_next=True,
                cursor="thread-cursor",
            )
        assert 'id:"thread-2"' in query
        assert 'after:"comment-cursor"' in query
        return thread_comments_payload([32])

    assert fetch_resolved_review_comment_ids(
        owner="o",
        name="r",
        pr_number=231,
        graphql=graphql,
    ) == {"11", "12", "31", "32"}
    assert len(queries) == 3
    assert "pageInfo{hasNextPage endCursor}" in queries[0]
    assert "comments(first:100)" in queries[0]


def test_fetch_resolved_review_comment_ids_raises_on_graphql_errors():
    def graphql(_query: str):
        return {"errors": [{"message": "limit exceeded"}]}

    with pytest.raises(RuntimeError, match="limit exceeded"):
        fetch_resolved_review_comment_ids(
            owner="o", name="r", pr_number=1, graphql=graphql
        )
