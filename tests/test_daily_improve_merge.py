"""daily_improve_merge のゲート判定・停止・マージ経路のテスト。"""

import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from ms_data.gh.review import daily_improve_merge
from ms_data.gh.review.argtypes import ReviewDeps

from auto_review_helpers import metrics, successful_ci_runs
from workflow_contract import assert_absent, assert_contains, step_block, workflow_text

REPO = "owner/repo"
HEAD = "head-sha"
BRANCH = "claude/daily-improve-20261026"


def make_pull(**overrides: Any) -> dict[str, Any]:
    pull = {
        "number": 368,
        "state": "open",
        "draft": False,
        "created_at": "2026-10-25T23:04:47Z",
        "user": {"login": "owner"},
        "base": {"ref": "main"},
        "head": {"ref": BRANCH, "sha": HEAD, "repo": {"full_name": REPO}},
    }
    pull.update(overrides)
    return pull


class FakeGh:
    """`gh pr view` / CI runs / `gh pr merge` を記録しながら応答する run_gh 代替。"""

    def __init__(self, *, ci_payload: str, fail_merge: bool) -> None:
        self.fail_merge = fail_merge
        self.ci_payload = ci_payload.replace("data/auto-update-20260531", BRANCH)
        self.merged = False
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], **_kwargs: Any) -> str:
        self.calls.append(list(args))
        if args[1:3] == ["pr", "view"]:
            state = "MERGED" if self.merged else "OPEN"
            merge = '{"oid": "merge-sha"}' if self.merged else "null"
            return f'{{"state": "{state}", "headRefOid": "{HEAD}", "mergeCommit": {merge}}}'
        if args[1] == "api":
            return self.ci_payload
        if args[1:3] == ["pr", "merge"]:
            if self.fail_merge:
                raise subprocess.CalledProcessError(1, args)
            self.merged = True
            return ""
        raise AssertionError(f"unexpected gh call: {args}")


def run(
    tmp_path: Path,
    fake_gh: Any,
    *,
    pull: dict | None,
    gate: dict,
    ci_payload: str | None = None,
    auto: bool = False,
    fail_merge: bool = False,
) -> tuple[int, str, FakeGh, list[dict]]:
    fake_gh.responses[f"repos/{REPO}/pulls/368"] = pull
    fake_gh.repo = REPO
    runner = FakeGh(
        ci_payload=ci_payload or successful_ci_runs(HEAD), fail_merge=fail_merge
    )
    collected: list[dict] = []

    def collect(**kwargs: Any) -> dict:
        collected.append(kwargs)
        return gate

    deps = replace(
        ReviewDeps.default(),
        client=lambda _repo: fake_gh,
        run_gh=runner,
        collect_metrics=collect,
        run_url=lambda: "https://example.invalid/run/1",
    )
    output = tmp_path / "output"
    code = daily_improve_merge.main(
        [
            "--repo",
            REPO,
            "--pr-number",
            "368",
            "--github-output",
            str(output),
            "--step-summary",
            str(tmp_path / "summary"),
            *(["--auto"] if auto else []),
        ],
        deps_factory=lambda: deps,
    )
    return code, output.read_text(encoding="utf-8"), runner, collected


CLEAN = metrics(
    merge_ok=True, terminal_count=1, no_issue_comment_count=1, stop_reason="none"
)


@pytest.mark.parametrize("auto", [False, True])
def test_merges_without_label_when_all_gates_pass(
    tmp_path: Path, fake_gh: Any, auto: bool
) -> None:
    code, output, runner, collected = run(
        tmp_path, fake_gh, pull=make_pull(), gate=CLEAN, auto=auto
    )

    assert code == 0
    assert "merged=true" in output
    assert "merge_commit_sha=merge-sha" in output
    merge_call = next(call for call in runner.calls if call[1:3] == ["pr", "merge"])
    assert merge_call[3] == "368"
    assert "--match-head-commit" in merge_call and HEAD in merge_call
    assert "--delete-branch" in merge_call
    assert collected[0]["head_sha"] == HEAD
    assert fake_gh.posted_comments == []


@pytest.mark.parametrize(
    "value",
    ["", "0", "0368", "-1", "+1", "1.5", "1e2", "３６８", "#368", "368\n", "1;exit"],
)
def test_invalid_pr_number_stops_before_api(tmp_path: Path, value: str) -> None:
    with pytest.raises(SystemExit, match="--pr-number"):
        daily_improve_merge.main(
            [
                "--repo",
                REPO,
                "--pr-number",
                value,
                "--github-output",
                str(tmp_path / "output"),
            ],
            deps_factory=lambda: pytest.fail("不正な番号で GitHub に接続した"),
        )


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"number": 369}, "pr_unavailable"),
        ({"state": "closed"}, "not_open"),
        ({"draft": True}, "draft"),
        ({"draft": None}, "pr_unavailable"),
        ({"base": {"ref": "develop"}}, "base_mismatch"),
        (
            {"head": {"ref": BRANCH, "sha": HEAD, "repo": {"full_name": "fork/repo"}}},
            "head_repo_mismatch",
        ),
        (
            {
                "head": {
                    "ref": "data/auto-update-20261026",
                    "sha": HEAD,
                    "repo": {"full_name": REPO},
                }
            },
            "head_ref_mismatch",
        ),
        ({"user": {"login": "someone"}}, "author_mismatch"),
        ({"head": {"ref": BRANCH, "repo": {"full_name": REPO}}}, "head_sha_missing"),
    ],
)
def test_ineligible_pr_stops_without_writes(
    tmp_path: Path, fake_gh: Any, overrides: dict, reason: str
) -> None:
    fake_gh.api_json = Mock(wraps=fake_gh.api_json)
    code, output, runner, collected = run(
        tmp_path, fake_gh, pull=make_pull(**overrides), gate=CLEAN
    )

    assert code == 1
    assert f"skip_reason={reason}" in output
    assert runner.calls == []
    assert collected == []
    fake_gh.api_json.assert_called_once_with(f"repos/{REPO}/pulls/368")
    assert fake_gh.posted_comments == []
    assert reason in (tmp_path / "summary").read_text(encoding="utf-8")


def test_pr_lookup_error_does_not_comment_on_issue(
    tmp_path: Path, fake_gh: Any
) -> None:
    fake_gh.api_json = Mock(side_effect=subprocess.CalledProcessError(1, ["gh", "api"]))
    code, output, runner, collected = run(tmp_path, fake_gh, pull=None, gate=CLEAN)

    assert code == 1
    assert "skip_reason=error_CalledProcessError" in output
    fake_gh.api_json.assert_called_once_with(f"repos/{REPO}/pulls/368")
    assert runner.calls == collected == []


@pytest.mark.parametrize(
    ("gate", "reason"),
    [
        (
            metrics(finding_count=1, review_complete=True, stop_reason="findings"),
            "codex_findings",
        ),
        (metrics(stop_reason="no_response"), "codex_no_response"),
    ],
)
def test_codex_gate_blocks_merge(
    tmp_path: Path, fake_gh: Any, gate: dict, reason: str
) -> None:
    code, output, runner, _collected = run(
        tmp_path, fake_gh, pull=make_pull(), gate=gate
    )

    assert code == 1
    assert f"skip_reason={reason}" in output
    assert not any(call[1:3] == ["pr", "merge"] for call in runner.calls)
    [(endpoint, comment)] = fake_gh.posted_comments
    assert endpoint == f"repos/{REPO}/issues/368/comments"
    assert_contains(
        comment,
        [
            reason,
            HEAD,
            "Run workflow",
            "main",
            "pr_number",
            "368",
            "https://example.invalid/run/1",
        ],
    )
    assert "ラベル" not in comment


@pytest.mark.parametrize(
    ("ci_payload", "reason"),
    [
        ("[]", "ci_not_found"),
        (successful_ci_runs("other-sha"), "ci_target_mismatch"),
        (
            successful_ci_runs(HEAD).replace(
                "data/auto-update-20260531", "claude/other"
            ),
            "ci_target_mismatch",
        ),
        (successful_ci_runs(HEAD).replace("completed", "in_progress"), "ci_incomplete"),
        (successful_ci_runs(HEAD).replace('"success"', '"failure"'), "ci_not_success"),
    ],
)
def test_ci_gate_blocks_manual_merge(
    tmp_path: Path, fake_gh: Any, ci_payload: str, reason: str
) -> None:
    code, output, runner, _collected = run(
        tmp_path, fake_gh, pull=make_pull(), gate=CLEAN, ci_payload=ci_payload
    )

    assert code == 1
    assert f"skip_reason={reason}" in output
    assert reason in fake_gh.posted_comments[0][1]
    assert not any(call[1:3] == ["pr", "merge"] for call in runner.calls)


def test_workflow_dispatch_uses_main_and_same_pr_for_concurrency_and_merge() -> None:
    text = workflow_text("daily_improve_merge.yml")
    trigger = step_block(text, start="  workflow_dispatch:", end="  issue_comment:")
    assert_contains(
        trigger, ["inputs:", "pr_number:", "required: true", "type: string"]
    )
    pr = "${{ inputs.pr_number || github.event.issue.number || github.event.workflow_run.pull_requests[0].number }}"
    assert_contains(
        text,
        [
            "(github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main')",
            f"group: daily-improve-merge-{pr}",
            "cancel-in-progress: false",
            "persist-credentials: false",
            "GH_TOKEN: ${{ github.token }}",
            f"PR_NUMBER: {pr}",
            "AUTO_MODE: ${{ github.event_name != 'workflow_dispatch' }}",
            "uv run python -m ms_data.gh.review.daily_improve_merge",
            '--pr-number "${PR_NUMBER}"',
        ],
    )
    before_checkout = step_block(
        text, start="    steps:", end="- uses: actions/checkout@"
    )
    assert 'test "$GITHUB_REF" = refs/heads/main' in before_checkout
    assert_absent(
        text,
        [
            "pull_request_target",
            "labeled",
            "github.event.label",
            "issues: write",
            "\n  pull_request_review:",
            "\n  pull_request:",
            "github.event.pull_request.",
            "ref:",
        ],
    )
    assert "${{" not in text.split("run: |", 1)[1]


@pytest.mark.parametrize("auto", [False, True])
def test_merge_error_fails_and_only_comments_in_manual_mode(
    tmp_path: Path, fake_gh: Any, auto: bool
) -> None:
    fake_gh.api_json = Mock(wraps=fake_gh.api_json)
    code, output, _runner, _collected = run(
        tmp_path, fake_gh, pull=make_pull(), gate=CLEAN, auto=auto, fail_merge=True
    )

    assert code == 1
    assert "skip_reason=error_CalledProcessError" in output
    if auto:
        assert fake_gh.posted_comments == []
    else:
        assert "error_CalledProcessError" in fake_gh.posted_comments[0][1]
    assert all(
        call.kwargs.get("method") != "DELETE"
        for call in fake_gh.api_json.call_args_list
    )


def test_stop_comment_failure_is_reported_in_summary(
    tmp_path: Path, fake_gh: Any
) -> None:
    fake_gh.post_issue_comment = Mock(
        side_effect=subprocess.CalledProcessError(1, ["gh", "api"])
    )
    code, output, runner, _collected = run(
        tmp_path, fake_gh, pull=make_pull(), gate=metrics(stop_reason="no_response")
    )

    assert code == 1
    assert "skip_reason=codex_no_response" in output
    assert runner.calls == []
    summary = (tmp_path / "summary").read_text(encoding="utf-8")
    assert_contains(summary, ["#368", "codex_no_response", "- stop_comment: failed"])


@pytest.mark.parametrize(
    ("pull_overrides", "gate", "ci_payload", "reason"),
    [
        ({}, metrics(stop_reason="no_response"), None, "codex_no_response"),
        ({}, CLEAN, "[]", "ci_not_found"),
        (
            {
                "head": {
                    "ref": "data/auto-update-20261105",
                    "sha": HEAD,
                    "repo": {"full_name": REPO},
                }
            },
            CLEAN,
            None,
            "head_ref_mismatch",
        ),
    ],
)
def test_auto_mode_waits_quietly_when_gate_not_met(
    tmp_path: Path,
    fake_gh: Any,
    pull_overrides: dict,
    gate: dict,
    ci_payload: str | None,
    reason: str,
) -> None:
    code, output, runner, _collected = run(
        tmp_path,
        fake_gh,
        pull=make_pull(**pull_overrides),
        gate=gate,
        ci_payload=ci_payload,
        auto=True,
    )

    assert code == 0
    assert f"skip_reason={reason}" in output
    assert not any(call[1:3] == ["pr", "merge"] for call in runner.calls)
    assert fake_gh.posted_comments == []


def test_workflow_auto_triggers_are_limited_to_codex_and_claude_ci() -> None:
    text = workflow_text("daily_improve_merge.yml")

    assert_contains(
        text,
        [
            "issue_comment:",
            "types: [created, edited]",
            "github.event.comment.user.login == 'chatgpt-codex-connector[bot]'",
            "workflow_run:",
            "workflows: [ci]",
            "github.event.workflow_run.conclusion == 'success'",
            "startsWith(github.event.workflow_run.head_branch, 'claude/')",
            "github.event.workflow_run.event == 'pull_request'",
            "github.event.issue.pull_request",
            'if [[ "${AUTO_MODE}" == "true" ]]; then',
            "args+=(--auto)",
            '"${args[@]}"',
        ],
    )
