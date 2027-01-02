"""resolve-target-pr / establish-baseline サブコマンドと baseline 依存 metrics のテスト。"""

import pytest

from ms_data.gh.review.auto_review_merge import collect_review_metrics

from auto_review_helpers import (
    BASELINE,
    CODEX_BOT,
    HEAD_SHA,
    auto_update_pr,
    run_main,
)

# ---------------------------------------------------------------------------
# 層B: cmd_*（main(argv) 経由、出力は tmp_path）
# ---------------------------------------------------------------------------


def _resolve_target_pr_argv(out):
    return [
        "resolve-target-pr",
        "--repo",
        "owner/repo",
        "--run-id",
        "111",
        "--run-created-at",
        "2026-05-31T09:00:25Z",
        "--github-output",
        str(out),
    ]


def _establish_baseline_argv(out):
    return [
        "establish-baseline",
        "--repo",
        "owner/repo",
        "--pr-number",
        "97",
        "--github-output",
        str(out),
    ]


def test_cmd_resolve_target_pr_writes_outputs(
    fake_gh, read_github_output, tmp_path, capsys
):
    fake_gh.responses["/pulls?state=open"] = [
        auto_update_pr(
            number=97,
            created_at=BASELINE,
            head_sha=HEAD_SHA,
            body="source_run_id:111",
        )
    ]
    out = tmp_path / "out.txt"

    rc = run_main(_resolve_target_pr_argv(out), fake_gh)

    assert rc == 0
    outputs = read_github_output(out)
    assert outputs["skip"] == "false"
    assert outputs["pr"] == "97"
    assert outputs["head_sha"] == HEAD_SHA
    assert outputs["resolved_by"] == "source_run_id_marker"
    assert "Resolved PR #97" in capsys.readouterr().out


def test_cmd_resolve_target_pr_skip_path(fake_gh, read_github_output, tmp_path, capsys):
    out = tmp_path / "out.txt"

    rc = run_main(_resolve_target_pr_argv(out), fake_gh)

    assert rc == 0
    outputs = read_github_output(out)
    assert outputs["skip"] == "true"
    assert outputs["skip_reason"] == "no_target_pr"
    assert "No matching open PR found." in capsys.readouterr().out


@pytest.mark.parametrize(
    ("committer_date", "timeline", "expected_baseline"),
    [
        # committer が PR created_at より古い場合は PR created_at を採用
        pytest.param("2026-05-30T01:00:00Z", None, BASELINE, id="pr-created-at"),
        pytest.param(
            "2026-05-31T15:00:00Z",
            None,
            "2026-05-31T15:00:00Z",
            id="commit-date-after-force-push",
        ),
        # 古い committer 日時を force-push しても、timeline の最終 force-push が勝つ
        pytest.param(
            "2026-05-30T01:00:00Z",
            [
                {"event": "committed", "created_at": "2026-05-31T17:00:00Z"},
                {
                    "event": "head_ref_force_pushed",
                    "created_at": "2026-05-31T12:00:00Z",
                },
                {
                    "event": "head_ref_force_pushed",
                    "created_at": "2026-05-31T18:00:00Z",
                },
            ],
            "2026-05-31T18:00:00Z",
            id="latest-force-push-event",
        ),
    ],
)
def test_cmd_establish_baseline(
    fake_gh, read_github_output, tmp_path, committer_date, timeline, expected_baseline
):
    fake_gh.responses["/pulls/97"] = auto_update_pr(
        number=97, created_at=BASELINE, head_sha=HEAD_SHA
    )
    fake_gh.responses[f"/commits/{HEAD_SHA}"] = {
        "commit": {"committer": {"date": committer_date}}
    }
    if timeline is not None:
        fake_gh.responses["/issues/97/timeline"] = timeline
    out = tmp_path / "out.txt"

    rc = run_main(_establish_baseline_argv(out), fake_gh)

    assert rc == 0
    assert read_github_output(out)["baseline_created_at"] == expected_baseline
    assert fake_gh.posted_comments == []


def test_collect_review_metrics_ignores_old_no_issue_before_force_push_baseline(
    fake_gh,
):
    # force-push 後の HEAD committer 日時を since にすると、旧 no-issue は terminal にならない
    fake_gh.responses["/issues/97/comments"] = [
        {
            "user": {"login": CODEX_BOT},
            "created_at": "2026-05-31T10:00:00Z",
            "body": "Codex Review: Didn't find any major issues. 旧 HEAD 向け",
        }
    ]

    metrics = collect_review_metrics(
        client=fake_gh,
        pr_number="97",
        head_sha=HEAD_SHA,
        trigger_comment_ids=[],
        since="2026-05-31T15:00:00Z",
    )

    assert metrics["terminal_count"] == 0
    assert metrics["no_issue_comment_count"] == 0
    assert metrics["merge_ok"] is False
    assert metrics["stop_reason"] == "no_response"
