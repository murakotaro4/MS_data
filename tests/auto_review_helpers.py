"""auto_review_merge の cmd_* テストが共有する定数・スタブ・main ラッパー。

各 test_auto_review_*.py から import する（pytest が tests/ を
sys.path に載せる前提。conftest の fake_gh / fake_time fixture と併用）。
"""

import json
from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import Any

from ms_data.gh.review.argtypes import GITHUB_ACTIONS_BOT, ReviewDeps
from ms_data.gh.review.auto_review_markers import stop_marker
from ms_data.gh.review.auto_review_merge import main

CODEX_BOT = "chatgpt-codex-connector[bot]"
HEAD_SHA = "abc123"
PAT_LOGIN = "codex-trigger-user"
BASELINE = "2026-05-31T09:10:00Z"
HEAD_REF = "data/auto-update-20260531"
REPO = "owner/repo"


def make_deps(fake_gh=None, fake_time=None, **changes) -> ReviewDeps:
    """ReviewDeps.default() に必要な依存だけ差し替えて返す。"""
    deps = ReviewDeps.default()
    if fake_gh is not None:
        deps = replace(deps, client=lambda _: fake_gh)
    if fake_time is not None:
        deps = replace(deps, clock=fake_time)
    if changes:
        deps = replace(deps, **changes)
    return deps


def run_main(argv, fake_gh=None, fake_time=None, **changes):
    """ReviewDeps を差し替えて auto_review_merge.main を実行する。"""
    deps = make_deps(fake_gh=fake_gh, fake_time=fake_time, **changes)
    return main(argv, deps_factory=lambda: deps)


def auto_update_pr(
    *,
    number: int | None = 97,
    report_date: str = "20260531",
    head_sha: str = HEAD_SHA,
    head_ref: str | None = None,
    body: str = "source_run_id:111",
    login: str = GITHUB_ACTIONS_BOT,
    base_ref: str = "main",
    repo: str = REPO,
    created_at: str = BASELINE,
) -> dict[str, Any]:
    """自動更新 PR の GitHub REST ペイロードを生成する。"""
    return {
        "number": number,
        "created_at": created_at,
        "user": {"login": login},
        "base": {"ref": base_ref},
        "head": {
            "ref": (
                head_ref if head_ref is not None else f"data/auto-update-{report_date}"
            ),
            "sha": head_sha,
            "repo": {"full_name": repo},
        },
        "body": body,
    }


def bot_comment(
    body: str,
    *,
    comment_id: int = 1,
    login: str = GITHUB_ACTIONS_BOT,
    created_at: str = BASELINE,
) -> dict[str, Any]:
    """Issue コメントの GitHub REST ペイロードを生成する。"""
    return {
        "id": comment_id,
        "created_at": created_at,
        "user": {"login": login},
        "body": body,
    }


def stop_comment(
    reason: str,
    head_sha: str,
    run_id: str = "99",
    *,
    comment_id: int = 1,
    login: str = GITHUB_ACTIONS_BOT,
    created_at: str = "2026-05-31T12:00:00Z",
) -> dict[str, Any]:
    """auto-review-stop マーカー付きの Issue コメントを生成する。"""
    return bot_comment(
        f"stopped\n\n{stop_marker(reason, run_id, head_sha)}",
        comment_id=comment_id,
        login=login,
        created_at=created_at,
    )


def codex_review(
    commit_id: str = HEAD_SHA, *, login: str = CODEX_BOT
) -> dict[str, Any]:
    return {"user": {"login": login}, "commit_id": commit_id}


def codex_summary_body(head_sha: str, **changes: object) -> str:
    review = {
        "commit_sha": head_sha,
        "status": "completed",
        "has_any_findings": False,
        "has_unresolved_findings": False,
        **changes,
    }
    state = json.dumps({"code_review": review, "security_review": {"status": None}})
    return (
        "<!-- codex-pull-request-review-summary -->\n"
        f"<!-- codex-review-state:v1 {state} -->\n\n"
        "<details><summary>Codex Review Summary: ✅ Completed</summary></details>"
    )


def codex_finding(
    commit_id: str = HEAD_SHA,
    *,
    login: str = CODEX_BOT,
    path: str | None = "msData.json",
    line: Any = 12,
    body: str | None = "ここにバグがあります",
    **extra: Any,
) -> dict[str, Any]:
    return {
        "user": {"login": login},
        "commit_id": commit_id,
        "path": path,
        "line": line,
        "body": body,
        **extra,
    }


def review_thread_node(
    thread_id: str,
    comment_ids: Iterable[int],
    *,
    resolved: bool = True,
    has_next_comments: bool = False,
    comment_cursor: str | None = None,
) -> dict[str, Any]:
    """GraphQL reviewThreads.nodes の 1 要素を生成する。"""
    return {
        "id": thread_id,
        "isResolved": resolved,
        "comments": {
            "pageInfo": {
                "hasNextPage": has_next_comments,
                "endCursor": comment_cursor,
            },
            "nodes": [{"databaseId": cid} for cid in comment_ids],
        },
    }


def review_threads_payload(
    nodes: list[dict[str, Any]],
    *,
    has_next: bool = False,
    cursor: str | None = None,
) -> dict[str, Any]:
    """GraphQL reviewThreads 応答を生成する。"""
    return {
        "data": {
            "repository": {
                "pullRequest": {
                    "reviewThreads": {
                        "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                        "nodes": nodes,
                    }
                }
            }
        }
    }


def thread_comments_payload(
    comment_ids: Iterable[int],
    *,
    has_next: bool = False,
    cursor: str | None = None,
) -> dict[str, Any]:
    """GraphQL node.comments 応答を生成する。"""
    return {
        "data": {
            "node": {
                "comments": {
                    "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                    "nodes": [{"databaseId": cid} for cid in comment_ids],
                }
            }
        }
    }


def metrics(**overrides) -> dict[str, Any]:
    base = {
        "review_count": 0,
        "finding_count": 0,
        "reaction_count": 0,
        "issue_comment_count": 0,
        "no_issue_comment_count": 0,
        "disconnect_count": 0,
        "terminal_count": 0,
        "review_complete": False,
        "merge_ok": False,
        "stop_reason": "no_response",
    }
    base.update(overrides)
    return base


def script_metrics(script: list[dict]):
    """collect_review_metrics を呼び出し回数で返値を切り替えるスタブに差し替える。"""
    calls: list[dict] = []

    def fake(**kwargs):
        index = min(len(calls), len(script) - 1)
        calls.append(kwargs)
        return script[index]

    return calls, fake


def ci_run(head_sha: str = HEAD_SHA, /, **overrides: Any) -> dict[str, Any]:
    """最新HEADの成功CI run 1件を生成する。"""
    run: dict[str, Any] = {
        "id": 38022150738,
        "created_at": "2026-10-10T03:53:35Z",
        "head_sha": head_sha,
        "head_branch": HEAD_REF,
        "event": "pull_request",
        "path": ".github/workflows/ci.yml",
        "status": "completed",
        "conclusion": "success",
    }
    run.update(overrides)
    return run


def successful_ci_runs(head_sha: str) -> str:
    """最新HEADの成功CIを縮約したRESTレスポンス。"""
    return json.dumps([ci_run(head_sha)])


def pr_view_json(state: str, *, head_sha: str = HEAD_SHA, merge_sha: str = "") -> str:
    """`gh pr view --json state,headRefOid,mergeCommit` 応答を生成する。"""
    return json.dumps(
        {
            "state": state,
            "headRefOid": head_sha,
            "mergeCommit": {"oid": merge_sha} if merge_sha else None,
        }
    )


def script_merge_gh(
    views: Iterable[str],
    *,
    head_sha: str = HEAD_SHA,
    ci_payload: str | None = None,
    fail_on: Callable[[list[str]], bool] | None = None,
) -> tuple[list[list[str]], Callable[[list[str]], str]]:
    """`gh pr view` と CI 照会へ応答する `run_gh` スタブを生成する。"""
    calls: list[list[str]] = []
    scripted = iter(views)
    ci_response = successful_ci_runs(head_sha) if ci_payload is None else ci_payload

    def run_gh(command: list[str]) -> str:
        calls.append(command)
        if fail_on is not None and fail_on(command):
            raise RuntimeError("injected notification failure")
        if command[1:2] == ["api"] and "/actions/workflows/ci.yml/runs?" in command[2]:
            return ci_response
        if command[1:3] == ["pr", "view"]:
            return next(scripted)
        return ""

    return calls, run_gh
