"""auto review merge workflow の CLI エントリと GitHub 連携。"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ms_data.gh.gh_json import gh_api_json, run_gh
from ms_data.gh.outputs import append_step_summary, write_github_output
from ms_data.gh.review.argtypes import GITHUB_ACTIONS_BOT, ReviewDeps, _bool_text
from ms_data.gh.review.auto_review_gate import evaluate
from ms_data.gh.review.auto_review_markers import find_latest_bot_comment, stop_marker
from ms_data.gh.review.auto_review_pr import (
    cmd_establish_baseline,
    cmd_resolve_target_pr,
)
from ms_data.gh.review.auto_review_resume import cmd_resume
from ms_data.gh.review.auto_review_wait import (
    cmd_check_gate,
    cmd_export_findings,
    cmd_record_stop,
    cmd_wait_for_review,
    cmd_write_report,
)
from ms_data.gh.review.pr_merge import MergeResult, merge_pull_request
from ms_data.gh.review.review_threads import fetch_resolved_review_comment_ids


def dispatch_post_merge_notify(
    *,
    repo: str,
    merge_commit_sha: str,
    head_ref: str,
    source_run_id: str,
    deps: ReviewDeps,
) -> None:
    deps.run_gh(
        [
            "gh",
            "workflow",
            "run",
            "post_merge_notify.yml",
            "--repo",
            repo,
            "-f",
            f"merge_commit_sha={merge_commit_sha}",
            "-f",
            f"head_ref={head_ref}",
            "-f",
            f"source_run_id={source_run_id}",
        ]
    )


# CI 承認後の完了待ちだけで止まった場合は、翌朝 resume で CI 成功を再確認して回収する。
RESUMABLE_MERGE_STOP_REASONS = frozenset({"ci_approval_timeout"})


def post_merge_stop_comment(
    *,
    repo: str,
    pr_number: str,
    run_id: str,
    head_sha: str,
    reason: str,
    deps: ReviewDeps,
) -> None:
    marker = stop_marker(reason, run_id, head_sha)
    body = (
        "CI の実行を承認しましたが、待機時間内に CI の完了を確認できなかったため、"
        "自動マージを停止しました。翌朝 09:00 JST の自動レスキューで"
        f"CI 成功を再確認してマージします。 (run_id: {run_id})\n\n{marker}"
    )
    deps.run_gh(
        [
            "gh",
            "api",
            f"repos/{repo}/issues/{pr_number}/comments",
            "-X",
            "POST",
            "-f",
            f"body={body}",
        ]
    )


def _merge_failure_summary(result: MergeResult) -> list[str]:
    lines = ["### Merge failed", f"- reason: {result.skip_reason}"]
    if result.pr_state:
        lines.append(f"- pr_state: `{result.pr_state}`")
    return lines


def cmd_merge(args: argparse.Namespace, deps: ReviewDeps) -> int:
    """PR マージと通知 dispatch を一つの契約で実行する。"""
    result = merge_pull_request(
        repo=args.repo,
        pr_number=args.pr_number,
        head_ref=args.head_ref,
        head_sha=args.head_sha,
        deps=deps,
    )
    if not result.merged:
        print(f"Merge stopped: reason={result.skip_reason} pr_state={result.pr_state}")
        write_github_output(
            args.github_output,
            {
                "merged": "false",
                "skip_reason": result.skip_reason,
                "pr_state": result.pr_state,
            },
        )
        if result.skip_reason == "not_open" and args.skip_if_not_open:
            return 0
        summary = _merge_failure_summary(result)
        if result.skip_reason in RESUMABLE_MERGE_STOP_REASONS and args.run_id:
            try:
                post_merge_stop_comment(
                    repo=args.repo,
                    pr_number=args.pr_number,
                    run_id=args.run_id,
                    head_sha=args.head_sha,
                    reason=result.skip_reason,
                    deps=deps,
                )
                summary.append("- resume_marker_posted: true")
            except Exception as error:
                summary.append(f"- resume_marker_posted: false ({error})")
        append_step_summary(summary, args.step_summary)
        return 1

    # 通知が失敗しても、確定済みの merge 情報を失わないよう先に出力する。
    write_github_output(
        args.github_output,
        {
            "merged": "true",
            "merge_commit_sha": result.merge_commit_sha,
            "head_ref": result.head_ref,
            "skip_reason": "",
            "pr_state": result.pr_state,
        },
    )
    try:
        if args.dispatch_notify:
            dispatch_post_merge_notify(
                repo=args.repo,
                merge_commit_sha=result.merge_commit_sha,
                head_ref=result.head_ref,
                source_run_id=args.source_run_id,
                deps=deps,
            )
    except Exception as error:
        append_step_summary(
            [
                "### Merge succeeded, notification failed",
                f"- merge_commit_sha: `{result.merge_commit_sha}`",
                f"- error: {error}",
            ],
            args.step_summary,
        )
        return 1
    return 0


@dataclass
class GitHubClient:
    repo: str

    def _run(self, args: list[str]) -> str:
        return run_gh(args)

    def api_json(
        self,
        endpoint: str,
        *,
        method: str = "GET",
        fields: dict[str, str] | None = None,
        headers: list[str] | None = None,
        paginate: bool = False,
    ) -> Any:
        return gh_api_json(
            endpoint,
            method=method,
            fields=fields,
            headers=headers,
            paginate=paginate,
            runner=self._run,
        )

    def issue_comments(self, pr_number: str) -> list[dict[str, Any]]:
        return self.api_json(
            f"repos/{self.repo}/issues/{pr_number}/comments", paginate=True
        )

    def post_issue_comment(self, pr_number: str, body: str) -> dict[str, Any]:
        return self.api_json(
            f"repos/{self.repo}/issues/{pr_number}/comments",
            method="POST",
            fields={"body": body},
        )

    def issue_comment(self, comment_id: str) -> dict[str, Any]:
        return self.api_json(f"repos/{self.repo}/issues/comments/{comment_id}")

    def resolved_review_comment_ids(self, pr_number: str) -> set[str]:
        """解決済みレビュースレッドに属するコメント ID を返す。"""
        if "/" not in self.repo:
            raise ValueError(f"invalid repo: {self.repo}")
        if not str(pr_number).isdigit():
            raise ValueError(f"invalid pr_number: {pr_number}")
        owner, name = self.repo.split("/", 1)
        return fetch_resolved_review_comment_ids(
            owner=owner,
            name=name,
            pr_number=int(pr_number),
            graphql=lambda query: self.api_json(
                "graphql", method="POST", fields={"query": query}
            ),
        )


def post_codex_trigger_comment(
    *,
    repo: str,
    pr_number: str,
    body: str,
) -> dict[str, Any]:
    """``@codex review`` 投稿。``CODEX_TRIGGER_TOKEN`` があればそれで投稿する。"""
    token = os.environ.get("CODEX_TRIGGER_TOKEN", "").strip()
    if token:
        return gh_api_json(
            f"repos/{repo}/issues/{pr_number}/comments",
            method="POST",
            fields={"body": body},
            runner=lambda cmd: run_gh(cmd, env_overrides={"GH_TOKEN": token}),
        )
    return gh_api_json(
        f"repos/{repo}/issues/{pr_number}/comments",
        method="POST",
        fields={"body": body},
    )


def ensure_review_comment(
    *,
    client: GitHubClient,
    pr_number: str,
    marker: str,
    allowed_logins: set[str] | None = None,
    use_trigger_token: bool = False,
) -> tuple[str, str, bool]:
    logins = allowed_logins if allowed_logins is not None else {GITHUB_ACTIONS_BOT}
    existing = find_latest_bot_comment(client.issue_comments(pr_number), marker, logins)
    created_new = existing is None
    if existing is None:
        body = f"@codex review\n\n{marker}"
        if use_trigger_token:
            comment = post_codex_trigger_comment(
                repo=client.repo, pr_number=pr_number, body=body
            )
        else:
            comment = client.post_issue_comment(pr_number, body)
    else:
        comment = existing

    comment_id = str(comment.get("id") or "")
    detail = client.issue_comment(comment_id)
    created_at = str(detail.get("created_at") or comment.get("created_at") or "")
    return comment_id, created_at, created_new


def collect_review_metrics(
    *,
    client: GitHubClient,
    pr_number: str,
    head_sha: str,
    trigger_comment_ids: list[str],
    since: str,
) -> dict[str, Any]:
    reviews = client.api_json(
        f"repos/{client.repo}/pulls/{pr_number}/reviews", paginate=True
    )
    file_comments = client.api_json(
        f"repos/{client.repo}/pulls/{pr_number}/comments", paginate=True
    )
    issue_comments = client.issue_comments(pr_number)
    reactions: list[dict[str, Any]] = []
    for comment_id in trigger_comment_ids:
        reactions.extend(
            client.api_json(
                f"repos/{client.repo}/issues/comments/{comment_id}/reactions",
                paginate=True,
                headers=["Accept: application/vnd.github+json"],
            )
        )

    return evaluate(
        reviews=reviews,
        file_comments=file_comments,
        issue_comments=issue_comments,
        reactions=reactions,
        head_sha=head_sha,
        since=since,
        resolved_comment_ids=client.resolved_review_comment_ids(pr_number),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    resolve = sub.add_parser("resolve-target-pr")
    resolve.add_argument("--repo", required=True)
    resolve.add_argument("--run-id", required=True)
    resolve.add_argument("--run-created-at", required=True)
    resolve.add_argument("--github-output", type=Path, required=True)
    resolve.set_defaults(func=cmd_resolve_target_pr)

    baseline = sub.add_parser("establish-baseline")
    baseline.add_argument("--repo", required=True)
    baseline.add_argument("--pr-number", required=True)
    baseline.add_argument("--github-output", type=Path, required=True)
    baseline.set_defaults(func=cmd_establish_baseline)

    wait = sub.add_parser("wait-for-review")
    wait.add_argument("--repo", required=True)
    wait.add_argument("--pr-number", required=True)
    wait.add_argument("--head-sha", required=True)
    wait.add_argument("--baseline-created-at", required=True)
    wait.add_argument("--pat-available", required=True)
    wait.add_argument("--pat-login", default="")
    wait.add_argument("--max-attempts", required=True)
    wait.add_argument("--attempt-timeout-seconds", required=True)
    wait.add_argument("--poll-seconds", required=True)
    wait.add_argument("--settle-seconds", required=True)
    wait.add_argument("--github-output", type=Path, required=True)
    wait.add_argument("--step-summary", type=Path, default=None)
    wait.set_defaults(func=cmd_wait_for_review)

    gate = sub.add_parser("check-gate")
    gate.add_argument("--repo", required=True)
    gate.add_argument("--pr-number", required=True)
    gate.add_argument("--head-sha", required=True)
    gate.add_argument("--trigger-comment-ids", required=True)
    gate.add_argument("--first-trigger-created-at", required=True)
    gate.add_argument("--github-output", type=Path, required=True)
    gate.set_defaults(func=cmd_check_gate)

    record = sub.add_parser("record-stop")
    record.add_argument("--repo", required=True)
    record.add_argument("--pr-number", required=True)
    record.add_argument("--head-sha", required=True)
    record.add_argument("--findings", required=True)
    record.add_argument("--stop-reason", required=True)
    record.add_argument("--run-id", required=True)
    record.add_argument("--attempts-used", required=True)
    record.add_argument("--max-attempts", required=True)
    record.add_argument("--attempt-timeout-seconds", required=True)
    record.add_argument("--step-summary", type=Path, default=None)
    record.set_defaults(func=cmd_record_stop)

    export = sub.add_parser("export-findings")
    export.add_argument("--repo", required=True)
    export.add_argument("--pr-number", required=True)
    export.add_argument("--head-sha", required=True)
    export.add_argument("--out", type=Path, required=True)
    export.add_argument("--github-output", type=Path, required=True)
    export.set_defaults(func=cmd_export_findings)

    merge = sub.add_parser("merge")
    merge.add_argument("--repo", required=True)
    merge.add_argument("--pr-number", required=True)
    merge.add_argument("--head-ref", required=True)
    merge.add_argument("--head-sha", required=True)
    merge.add_argument("--source-run-id", required=True)
    merge.add_argument("--github-output", type=Path, required=True)
    merge.add_argument("--step-summary", type=Path, default=None)
    merge.add_argument("--skip-if-not-open", action="store_true")
    merge.add_argument(
        "--dispatch-notify", type=_bool_text, nargs="?", const=True, default=True
    )
    merge.add_argument("--run-id", default="")
    merge.set_defaults(func=cmd_merge)

    resume = sub.add_parser("resume")
    resume.add_argument("--repo", required=True)
    resume.add_argument("--run-id", required=True)
    resume.add_argument("--pat-available", required=True)
    resume.add_argument("--pat-login", default="")
    resume.add_argument("--max-candidates", default="3")
    resume.add_argument("--retry-wait-seconds", default="300")
    resume.add_argument("--poll-seconds", default="30")
    resume.add_argument("--github-output", type=Path, required=True)
    resume.add_argument("--step-summary", type=Path, default=None)
    resume.set_defaults(func=cmd_resume)

    report = sub.add_parser("write-report")
    report.add_argument("--report-date", required=True)
    report.add_argument("--run-id", required=True)
    report.add_argument("--pr-number", required=True)
    report.add_argument("--head-ref", required=True)
    report.add_argument("--head-sha", required=True)
    report.add_argument("--responded", default="")
    report.add_argument("--attempts-used", default="")
    report.add_argument("--max-attempts", default="")
    report.add_argument("--attempt-timeout-seconds", default="")
    report.add_argument("--poll-seconds", default="")
    report.add_argument("--settle-seconds", default="")
    report.add_argument("--response-attempt", default="")
    report.add_argument("--response-seconds", default="")
    report.add_argument("--trigger-comment-ids", default="")
    report.add_argument("--first-trigger-created-at", default="")
    report.add_argument("--findings", default="")
    report.add_argument("--review-complete", default="")
    report.add_argument("--merge-ok", default="")
    report.add_argument("--merged", default="")
    report.add_argument("--merge-outcome", default="")
    report.add_argument("--stop-reason", default="")
    report.add_argument("--out", type=Path, required=True)
    report.add_argument("--step-summary", type=Path, default=None)
    report.set_defaults(func=cmd_write_report)

    return parser


def main(
    argv: list[str] | None = None,
    *,
    deps_factory: Callable[[], ReviewDeps] = ReviewDeps.default,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    deps = deps_factory()
    return args.func(args, deps)


if __name__ == "__main__":
    raise SystemExit(main())
