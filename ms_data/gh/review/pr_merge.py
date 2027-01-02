"""PR の共通 merge 経路（HEAD 固定・最新 HEAD CI の成功確認つきマージ）。

``auto review merge``（review-and-merge / resume）と ``daily improve merge`` が
同じゲートでマージするための実装。CLI や通知は呼び出し側のモジュールが持つ。
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

from ms_data.gh import gh_json
from ms_data.gh.review.argtypes import ReviewDeps
from ms_data.gh.review.auto_ci_approval import approve_and_wait_ci


@dataclass(frozen=True)
class MergeResult:
    """PR マージ結果と、再実行時にも判定可能な停止理由。"""

    merged: bool
    merge_commit_sha: str
    head_ref: str
    skip_reason: str
    pr_state: str


def _view_merge_state(*, repo: str, pr_number: str, deps: ReviewDeps) -> dict[str, Any]:
    output = gh_json._run_gh_get_with_runner(
        [
            "gh",
            "pr",
            "view",
            pr_number,
            "--repo",
            repo,
            "--json",
            "state,headRefOid,mergeCommit",
        ],
        runner=deps.run_gh,
        sleeper=deps.clock.sleep,
    )
    value = json.loads(output)
    if not isinstance(value, dict):
        raise ValueError("gh pr view returned a non-object JSON value")
    return value


def merge_pull_request(
    *,
    repo: str,
    pr_number: str,
    head_ref: str,
    head_sha: str,
    deps: ReviewDeps,
) -> MergeResult:
    """評価済み HEAD の PR をマージし、GitHub の確定状態を返す。"""
    before = _view_merge_state(repo=repo, pr_number=pr_number, deps=deps)
    state = str(before.get("state") or "").upper()
    current_sha = str(before.get("headRefOid") or "")
    if state == "MERGED":
        if current_sha != head_sha:
            return MergeResult(False, "", head_ref, "head_sha_mismatch", state)
        merge_commit = before.get("mergeCommit")
        merge_commit_sha = (
            str(merge_commit.get("oid") or "") if isinstance(merge_commit, dict) else ""
        )
        if not merge_commit_sha:
            return MergeResult(False, "", head_ref, "empty_merge_commit", state)
        return MergeResult(True, merge_commit_sha, head_ref, "already_merged", state)
    if state != "OPEN":
        return MergeResult(False, "", head_ref, "not_open", state)

    if current_sha != head_sha:
        return MergeResult(False, "", head_ref, "head_sha_mismatch", state)

    ci_reason = _latest_head_ci_skip_reason(
        repo=repo, head_ref=head_ref, head_sha=head_sha, deps=deps, pr_number=pr_number
    )
    if ci_reason:
        return MergeResult(False, "", head_ref, ci_reason, state)

    deps.run_gh(
        [
            "gh",
            "pr",
            "merge",
            pr_number,
            "--repo",
            repo,
            "--merge",
            "--delete-branch",
            "--match-head-commit",
            head_sha,
        ]
    )

    after = _view_merge_state(repo=repo, pr_number=pr_number, deps=deps)
    state = str(after.get("state") or "").upper()
    if state != "MERGED":
        return MergeResult(False, "", head_ref, "not_merged_state", state)

    merge_commit = after.get("mergeCommit")
    merge_commit_sha = (
        str(merge_commit.get("oid") or "") if isinstance(merge_commit, dict) else ""
    )
    if not merge_commit_sha:
        return MergeResult(False, "", head_ref, "empty_merge_commit", state)
    return MergeResult(True, merge_commit_sha, head_ref, "", state)


def _list_ci_runs(*, repo: str, query: str, paginate: bool, deps: ReviewDeps) -> Any:
    """ci.yml の run 一覧（`.workflow_runs`）を取得する。"""
    command = ["gh", "api", f"repos/{repo}/actions/workflows/ci.yml/runs?{query}"]
    if paginate:
        command.append("--paginate")
    command += ["--jq", ".workflow_runs"]
    output = gh_json._run_gh_get_with_runner(
        command, runner=deps.run_gh, sleeper=deps.clock.sleep
    )
    return gh_json.parse_json_stream(output)


def _latest_head_ci_skip_reason(
    *, repo: str, head_ref: str, head_sha: str, deps: ReviewDeps, pr_number: str = ""
) -> str:
    """対象 HEAD の最新 CI が成功した場合だけ空文字を返す。"""
    query = urlencode({"head_sha": head_sha, "event": "pull_request", "per_page": 100})
    try:
        runs = _list_ci_runs(repo=repo, query=query, paginate=True, deps=deps)
        if not isinstance(runs, list):
            return "ci_unavailable"
        if not runs:
            # 実行承認待ち（action_required）の run が、絞り込み付き一覧にだけ
            # 出ないことがある（2026-11-17、PR #410）。絞り込みなしの最新一覧から
            # 同じ HEAD・event の run を探す。以降の検証は同じ。
            recent = _list_ci_runs(
                repo=repo,
                query=urlencode({"per_page": 100}),
                paginate=False,
                deps=deps,
            )
            if not isinstance(recent, list):
                return "ci_unavailable"
            runs = [
                run
                for run in recent
                if isinstance(run, dict)
                and run.get("head_sha") == head_sha
                and run.get("event") == "pull_request"
            ]
        if not runs:
            return "ci_not_found"
        if any(
            not isinstance(run, dict)
            or type(run.get("id")) is not int
            or run["id"] <= 0
            or not isinstance(run.get("created_at"), str)
            or not run["created_at"].endswith("Z")
            for run in runs
        ):
            return "ci_unavailable"
        latest = max(
            runs,
            key=lambda run: (datetime.fromisoformat(run["created_at"]), run["id"]),
        )
        print(
            f"Latest HEAD CI: run_id={latest['id']} "
            f"attempt={latest.get('run_attempt')} "
            f"status={latest.get('status')} "
            f"conclusion={latest.get('conclusion')}"
        )
        workflow_path = latest.get("path")
        if (
            latest.get("head_sha") != head_sha
            or latest.get("head_branch") != head_ref
            or latest.get("event") != "pull_request"
            or not isinstance(workflow_path, str)
            or workflow_path.split("@", 1)[0] != ".github/workflows/ci.yml"
        ):
            return "ci_target_mismatch"
        if latest.get("status") != "completed":
            return "ci_incomplete"
        if latest.get("conclusion") == "action_required" and pr_number:
            reason = approve_and_wait_ci(
                repo=repo,
                pr_number=pr_number,
                ref=head_ref,
                sha=head_sha,
                run=latest,
                deps=deps,
            )
            if reason:
                return reason
            # 承認したrunだけで判断せず、最新HEAD CIを再取得する。
            # pr_numberを渡さないことで別runの再承認ループを防ぐ。
            return _latest_head_ci_skip_reason(
                repo=repo, head_ref=head_ref, head_sha=head_sha, deps=deps
            )
        if latest.get("conclusion") != "success":
            return "ci_not_success"
    except (subprocess.CalledProcessError, ValueError, TypeError):
        return "ci_unavailable"
    return ""
