"""改善 PR の自動・手動判定で、現 HEAD の Codex レビューと CI を確認してマージする。"""

from __future__ import annotations

import argparse
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ms_data.gh import pr_payload
from ms_data.gh.gh_json import login_of
from ms_data.gh.outputs import append_step_summary, write_github_output
from ms_data.gh.review.argtypes import ReviewDeps
from ms_data.gh.review.auto_review_pr import resolve_review_since
from ms_data.gh.review.pr_merge import merge_pull_request

HEAD_REF_PREFIX = "claude/"
BASE_REF = "main"


def eligibility_skip_reason(pull: dict[str, Any], *, repo: str) -> str:
    """マージ対象の PR なら空文字、対象外なら停止理由を返す。"""
    if pull.get("state") != "open":
        return "not_open"
    if not isinstance(pull.get("draft"), bool):
        return "pr_unavailable"
    if pull["draft"]:
        return "draft"
    if pr_payload.base_ref(pull) != BASE_REF:
        return "base_mismatch"
    if pr_payload.head_repo_full_name(pull) != repo:
        return "head_repo_mismatch"
    if not pr_payload.head_ref(pull).startswith(HEAD_REF_PREFIX):
        return "head_ref_mismatch"
    if login_of(pull) != repo.split("/", 1)[0]:
        return "author_mismatch"
    if not pr_payload.head_sha(pull):
        return "head_sha_missing"
    return ""


def codex_skip_reason(metrics: dict[str, Any]) -> str:
    """現 HEAD の Codex 判定が合格なら空文字を返す。"""
    if metrics.get("finding_count"):
        return "codex_findings"
    if not metrics.get("merge_ok"):
        return f"codex_{metrics.get('stop_reason') or 'not_ok'}"
    return ""


def stop_comment_body(
    *, reason: str, head_sha: str, pr_number: str, run_url: str
) -> str:
    lines = [
        f"自動マージを停止しました（理由: `{reason}`、HEAD: `{head_sha}`）。",
        "",
        "条件を満たした後も自動でマージされない場合は、Actions の "
        "`daily improve merge` → `Run workflow` で `main` を選び、"
        f"`pr_number` に `{pr_number}` を指定して再判定してください。",
    ]
    if run_url:
        lines.extend(["", f"実行ログ: {run_url}"])
    return "\n".join(lines)


def _stop(
    args: argparse.Namespace,
    deps: ReviewDeps,
    client: Any,
    *,
    reason: str,
    eligible_head_sha: str,
) -> int:
    print(f"Merge stopped: reason={reason}")
    write_github_output(args.github_output, {"merged": "false", "skip_reason": reason})
    summary = [
        "### Daily improve merge stopped",
        f"- PR: #{args.pr_number}",
        f"- reason: {reason}",
    ]
    if args.auto:
        # 自動判定は Codex と CI の両シグナルで何度も起動するため、ゲート未達は
        # 静かに終えて次のシグナルを待つ。例外だけをジョブ失敗として残す。
        append_step_summary(summary, args.step_summary)
        return 1 if reason.startswith("error_") else 0
    if eligible_head_sha and reason != "not_open":
        try:
            client.post_issue_comment(
                args.pr_number,
                stop_comment_body(
                    reason=reason,
                    head_sha=eligible_head_sha,
                    pr_number=args.pr_number,
                    run_url=deps.run_url(),
                ),
            )
        except Exception as error:
            summary.append(f"- stop_comment: failed ({error})")
    append_step_summary(summary, args.step_summary)
    return 1


def _gate_and_merge(
    args: argparse.Namespace, deps: ReviewDeps, client: Any, pull: dict[str, Any]
) -> tuple[str, str]:
    """ゲートを判定してマージし、(停止理由, merge commit SHA) を返す。"""
    head_sha = pr_payload.head_sha(pull)
    since = resolve_review_since(
        client=client,
        pr_number=args.pr_number,
        pr_created_at=str(pull.get("created_at") or ""),
        head_sha=head_sha,
    )
    metrics = deps.collect_metrics(
        client=client,
        pr_number=args.pr_number,
        head_sha=head_sha,
        trigger_comment_ids=[],
        since=since,
    )
    print(
        f"Codex gate: merge_ok={metrics.get('merge_ok')} "
        f"finding_count={metrics.get('finding_count')} "
        f"stop_reason={metrics.get('stop_reason')}"
    )
    reason = codex_skip_reason(metrics)
    if reason:
        return reason, ""

    result = merge_pull_request(
        repo=args.repo,
        pr_number=args.pr_number,
        head_ref=pr_payload.head_ref(pull),
        head_sha=head_sha,
        deps=deps,
    )
    if not result.merged:
        return result.skip_reason, ""
    return "", result.merge_commit_sha


def cmd_merge(args: argparse.Namespace, deps: ReviewDeps) -> int:
    client = deps.client(args.repo)
    eligible_head_sha = ""
    merge_commit_sha = ""
    try:
        pull = client.api_json(f"repos/{args.repo}/pulls/{args.pr_number}")
        if not isinstance(pull, dict) or str(pull.get("number")) != args.pr_number:
            reason = "pr_unavailable"
        else:
            reason = eligibility_skip_reason(pull, repo=args.repo)
            if not reason:
                eligible_head_sha = pr_payload.head_sha(pull)
                reason, merge_commit_sha = _gate_and_merge(args, deps, client, pull)
    except Exception as error:
        print(f"Gate or merge error: {error!r}")
        reason = f"error_{type(error).__name__}"
    if reason:
        return _stop(
            args, deps, client, reason=reason, eligible_head_sha=eligible_head_sha
        )

    write_github_output(
        args.github_output,
        {
            "merged": "true",
            "merge_commit_sha": merge_commit_sha,
            "skip_reason": "",
        },
    )
    append_step_summary(
        [
            "### Daily improve merge",
            f"- PR: #{args.pr_number}",
            f"- merged: `{eligible_head_sha}` -> `{merge_commit_sha}`",
        ],
        args.step_summary,
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo", default=os.getenv("GITHUB_REPOSITORY"), required=False
    )
    parser.add_argument("--pr-number", required=True)
    parser.add_argument("--github-output", type=Path, required=True)
    parser.add_argument("--step-summary", type=Path, default=None)
    parser.add_argument(
        "--auto",
        action="store_true",
        help="Codex / CI 完了で起動する自動判定（ゲート未達は成功終了）",
    )
    return parser


def main(
    argv: list[str] | None = None,
    *,
    deps_factory: Callable[[], ReviewDeps] = ReviewDeps.default,
) -> int:
    args = build_parser().parse_args(argv)
    if not args.repo or "/" not in args.repo:
        raise SystemExit("--repo (owner/name) is required")
    if not re.fullmatch(r"[1-9][0-9]*", args.pr_number):
        raise SystemExit("--pr-number は先頭に 0 のない半角の正整数で指定してください")
    return cmd_merge(args, deps_factory())


if __name__ == "__main__":
    raise SystemExit(main())
