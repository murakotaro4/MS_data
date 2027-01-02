import pytest

from ms_data.gh.review.auto_review_gate import NO_ISSUES_PREFIX, evaluate

from auto_review_helpers import CODEX_BOT, HEAD_SHA, codex_summary_body

SINCE = "2026-05-31T08:45:23Z"
AFTER_SINCE = "2026-05-31T08:47:49Z"
CODEX_USER = {"login": "chatgpt-codex-connector"}
FULL_HEAD = "a" * 40
DISCONNECT_BODY = "To use Codex here, create a Codex account and connect to github"


def _eval(
    *,
    reviews=(),
    file_comments=(),
    issue_comments=(),
    reactions=(),
    head_sha: str = HEAD_SHA,
    since: str = SINCE,
    resolved_comment_ids: set[str] | None = None,
) -> dict:
    return evaluate(
        reviews=list(reviews),
        file_comments=list(file_comments),
        issue_comments=list(issue_comments),
        reactions=list(reactions),
        head_sha=head_sha,
        since=since,
        resolved_comment_ids=resolved_comment_ids,
    )


def _issue_comment(
    body: str,
    *,
    created_at: str = AFTER_SINCE,
    user: dict = CODEX_USER,
    **extra,
) -> dict:
    return {"user": user, "created_at": created_at, "body": body, **extra}


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            "Codex Review: Didn't find any major issues. 確認済みです。",
            id="plain-comment",
        ),
        # PR #336 / #337 で誤停止した受領コメント形式
        pytest.param(
            "<!-- codex-review-receipt:v1 -->\n\n"
            "Codex Review: Didn't find any major issues. Hooray!\n\n"
            "**Reviewed commit:** `abc123`",
            id="receipt-marker",
        ),
    ],
)
def test_no_issue_comment_is_terminal_and_mergeable(body):
    result = _eval(issue_comments=[_issue_comment(body, created_at=AFTER_SINCE)])

    assert result["no_issue_comment_count"] == 1
    assert result["review_complete"] is True
    assert result["merge_ok"] is True
    assert result["stop_reason"] == "none"


def test_empty_review_summary_is_not_terminal() -> None:
    body = (
        "<!-- codex-pull-request-review-summary -->\n"
        "<!-- codex-review-state:v1 {} -->\n\n"
        "## Codex Review Summary\n"
        "Codex Review: Didn't find any major issues."
    )
    result = _eval(issue_comments=[_issue_comment(body, created_at=AFTER_SINCE)])

    assert result["no_issue_comment_count"] == 0
    assert result["merge_ok"] is False
    assert result["stop_reason"] == "no_response"


def test_summary_edited_for_new_head_is_terminal_but_old_receipt_is_not() -> None:
    comment = {
        "user": {"login": CODEX_BOT},
        "created_at": "2026-05-31T08:00:00Z",
        "updated_at": SINCE,
    }
    result = _eval(
        issue_comments=[
            {**comment, "body": codex_summary_body(FULL_HEAD)},
            {**comment, "body": NO_ISSUES_PREFIX},
        ],
        head_sha=FULL_HEAD,
        since=SINCE,
    )
    assert result["issue_comment_count"] == result["no_issue_comment_count"] == 1
    assert result["review_complete"] is result["merge_ok"] is True


@pytest.mark.parametrize("updated", [None, "bad-date", "2026-05-31T08:45:22Z"])
def test_summary_requires_a_valid_recent_timestamp(updated: str | None) -> None:
    result = _eval(
        issue_comments=[
            _issue_comment(
                codex_summary_body(FULL_HEAD),
                created_at="2026-05-31T08:00:00Z",
                updated_at=updated,
            )
        ],
        head_sha=FULL_HEAD,
        since=SINCE,
    )
    assert not result["merge_ok"]


@pytest.mark.parametrize(
    "body",
    [
        codex_summary_body(FULL_HEAD).replace("v1 ", "v2 "),
        codex_summary_body(FULL_HEAD).split(" -->\n\n")[0],
        codex_summary_body(FULL_HEAD).replace('{"code_review"', '{broken'),
        codex_summary_body(FULL_HEAD).replace('"code_review"', '"other"'),
        codex_summary_body(FULL_HEAD).replace('"has_any_findings": false,', ""),
        codex_summary_body(FULL_HEAD).replace(
            '"status":', '"status": "failed", "status":'
        ),
        codex_summary_body(FULL_HEAD) + codex_summary_body("b" * 40),
        "引用\n" + codex_summary_body(FULL_HEAD),
        "<!-- codex-pull-request-review-summary -->\n"
        "<!-- codex-review-state:v1 [] -->\n" + NO_ISSUES_PREFIX,
    ],
)
def test_invalid_or_ambiguous_summary_is_not_a_receipt(body: str) -> None:
    result = _eval(
        issue_comments=[_issue_comment(body, created_at=SINCE)],
        head_sha=FULL_HEAD,
        since=SINCE,
    )
    assert result["terminal_count"] == 0
    assert result["stop_reason"] == "no_response"


def test_generic_codex_comment_does_not_make_review_complete():
    result = _eval(
        issue_comments=[_issue_comment("I'll take a look.", created_at=AFTER_SINCE)]
    )

    assert result["issue_comment_count"] == 1
    assert result["review_complete"] is False
    assert result["merge_ok"] is False
    assert result["stop_reason"] == "no_response"


def test_codex_reaction_is_activity_but_not_review_complete():
    result = _eval(reactions=[{"user": CODEX_USER, "content": "+1"}])

    assert result["reaction_count"] == 1
    assert result["terminal_count"] == 0
    assert result["review_complete"] is False
    assert result["merge_ok"] is False
    assert result["stop_reason"] == "no_response"


def test_file_comment_blocks_merge_even_without_review_body():
    result = _eval(
        file_comments=[
            {"user": CODEX_USER, "commit_id": HEAD_SHA, "body": "Please fix this."}
        ],
        head_sha=HEAD_SHA,
    )

    assert result["review_complete"] is True
    assert result["merge_ok"] is False
    assert result["stop_reason"] == "findings"


def test_resolved_file_comment_does_not_block_merge():
    result = _eval(
        reviews=[{"user": CODEX_USER, "commit_id": HEAD_SHA}],
        file_comments=[
            {
                "id": 3820325517,
                "user": CODEX_USER,
                "commit_id": HEAD_SHA,
                "body": "Please fix this.",
            }
        ],
        head_sha=HEAD_SHA,
        resolved_comment_ids={"3820325517"},
    )

    assert result["finding_count"] == 0
    assert result["review_complete"] is True
    assert result["merge_ok"] is True
    assert result["stop_reason"] == "none"


def test_review_is_filtered_by_head_sha():
    result = _eval(
        reviews=[
            {"user": CODEX_USER, "commit_id": "old"},
            {"user": CODEX_USER, "commit_id": HEAD_SHA},
        ],
        head_sha=HEAD_SHA,
    )

    assert result["review_count"] == 1
    assert result["review_complete"] is True
    assert result["merge_ok"] is True


def test_disconnect_comment_sets_disconnected_without_terminal():
    result = _eval(
        issue_comments=[_issue_comment(DISCONNECT_BODY, created_at=AFTER_SINCE)],
        since=SINCE,
    )

    assert result["disconnect_count"] == 1
    assert result["terminal_count"] == 0
    assert result["review_complete"] is False
    assert result["merge_ok"] is False
    assert result["stop_reason"] == "disconnected"


def test_disconnect_comment_before_since_is_ignored():
    result = _eval(
        issue_comments=[
            _issue_comment(DISCONNECT_BODY, created_at="2026-05-31T08:00:00Z")
        ],
        since=SINCE,
    )

    assert result["disconnect_count"] == 0
    assert result["issue_comment_count"] == 0
    assert result["stop_reason"] == "no_response"


def test_findings_win_over_disconnect():
    result = _eval(
        file_comments=[
            {"user": CODEX_USER, "commit_id": HEAD_SHA, "body": "Please fix this."}
        ],
        issue_comments=[_issue_comment(DISCONNECT_BODY, created_at=AFTER_SINCE)],
        head_sha=HEAD_SHA,
        since=SINCE,
    )

    assert result["disconnect_count"] == 1
    assert result["stop_reason"] == "findings"


def _carried_finding() -> dict:
    # 旧 HEAD で投稿され、行が変わらず現 HEAD へ付け替えられた指摘（PR #339 の実例）
    return {
        "id": 4316414488,
        "user": CODEX_USER,
        "commit_id": HEAD_SHA,
        "original_commit_id": "old123",
        "body": "中スロット値を取得元の29に戻す",
    }


def test_carried_finding_alone_waits_for_current_head_review():
    result = _eval(file_comments=[_carried_finding()], head_sha=HEAD_SHA)

    assert result["carried_finding_count"] == 1
    assert result["review_complete"] is False
    assert result["merge_ok"] is False
    # 応答が無いまま打ち切られた場合は従来どおり findings で停止する
    assert result["finding_count"] == 1
    assert result["stop_reason"] == "findings"


def test_carried_finding_is_ignored_after_current_head_no_issue_comment():
    result = _eval(
        file_comments=[_carried_finding()],
        issue_comments=[
            _issue_comment(
                "<!-- codex-review-receipt:v1 -->\n\n"
                "Codex Review: Didn't find any major issues. Hooray!",
                created_at=AFTER_SINCE,
            )
        ],
        head_sha=HEAD_SHA,
        since=SINCE,
    )

    assert result["carried_finding_count"] == 1
    assert result["finding_count"] == 0
    assert result["review_complete"] is True
    assert result["merge_ok"] is True
    assert result["stop_reason"] == "none"


@pytest.mark.parametrize(
    ("finding", "body"),
    [
        pytest.param(
            {"user": CODEX_USER, "commit_id": HEAD_SHA, "body": "Please fix this."},
            "Codex Review: Didn't find any major issues. 確認済みです。",
            id="without-original-commit",
        ),
        pytest.param(
            _carried_finding() | {"original_commit_id": HEAD_SHA},
            "Codex Review: Didn't find any major issues.",
            id="original-commit-matches-head",
        ),
    ],
)
def test_current_head_finding_wins_over_no_issue_comment(finding, body):
    result = _eval(
        file_comments=[finding],
        issue_comments=[_issue_comment(body, created_at=AFTER_SINCE)],
        head_sha=HEAD_SHA,
        since=SINCE,
    )

    assert result["carried_finding_count"] == 0
    assert result["finding_count"] == 1
    assert result["review_complete"] is True
    assert result["merge_ok"] is False
    assert result["stop_reason"] == "findings"


def test_carried_finding_with_disconnect_still_stops_as_findings():
    result = _eval(
        file_comments=[_carried_finding()],
        issue_comments=[_issue_comment(DISCONNECT_BODY, created_at=AFTER_SINCE)],
        head_sha=HEAD_SHA,
        since=SINCE,
    )

    assert result["review_complete"] is False
    assert result["stop_reason"] == "findings"
