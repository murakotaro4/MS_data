import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from ms_data.gh import issue_upsert
from ms_data.gh import notify_failure as nf
from ms_data.gh.notify_failure import (
    ISSUE_LABEL,
    build_failure_details,
    ensure_failure_issue,
    notify_failure,
    should_notify,
)


@pytest.mark.parametrize(
    "conclusion",
    ["failure", "timed_out", "startup_failure", "action_required"],
)
def test_should_notify_target_conclusions(conclusion):
    assert should_notify(conclusion) is True


def test_should_not_notify_cancelled():
    assert should_notify("cancelled") is False


def test_find_open_issue_prefers_exact_open_title_and_label():
    issues = [
        {
            "number": 1,
            "state": "closed",
            "title": "[pipeline-failure] data update",
            "labels": [{"name": "pipeline-failure"}],
        },
        {
            "number": 2,
            "state": "open",
            "title": "[pipeline-failure] data update",
            "labels": [{"name": "pipeline-failure"}],
        },
    ]

    issue = issue_upsert.find_open_issue(
        issues, title="[pipeline-failure] data update", label=ISSUE_LABEL
    )

    assert issue is not None
    assert issue["number"] == 2


def test_find_open_issue_returns_none_without_open_match():
    issues = [
        {
            "number": 1,
            "state": "closed",
            "title": "[pipeline-failure] data update",
            "labels": [{"name": "pipeline-failure"}],
        }
    ]

    assert (
        issue_upsert.find_open_issue(
            issues, title="[pipeline-failure] data update", label=ISSUE_LABEL
        )
        is None
    )


def test_resolve_issue_creation_race_selects_lowest_number():
    issues = [
        {
            "number": 8,
            "state": "open",
            "title": "[pipeline-failure] data update",
            "labels": [{"name": "pipeline-failure"}],
            "body": "run 8 failure",
        },
        {
            "number": 7,
            "state": "open",
            "title": "[pipeline-failure] data update",
            "labels": [{"name": "pipeline-failure"}],
            "body": "run 7 failure",
        },
    ]

    resolution = issue_upsert.resolve_issue_creation_race(
        issues,
        title="[pipeline-failure] data update",
        created_number=8,
        label=ISSUE_LABEL,
    )
    assert resolution is not None
    assert resolution.canonical_number == 7
    assert [(item.number, item.body) for item in resolution.duplicates] == [
        (8, "run 8 failure")
    ]

    canonical_resolution = issue_upsert.resolve_issue_creation_race(
        issues,
        title="[pipeline-failure] data update",
        created_number=7,
        label=ISSUE_LABEL,
    )
    assert canonical_resolution is not None
    assert canonical_resolution.canonical_number == 7
    assert [item.number for item in canonical_resolution.duplicates] == [8]


def test_failure_details_contains_workflow_name_and_run_url():
    body = build_failure_details(
        workflow_name="data update",
        conclusion="failure",
        run_url="https://github.com/owner/repo/actions/runs/123",
        run_id="123",
        created_at="2026-07-18T09:00:00Z",
    )

    assert "data update" in body
    assert "https://github.com/owner/repo/actions/runs/123" in body


def _issue_runner(open_issues):
    calls = []

    def runner(cmd):
        calls.append(cmd)
        if cmd[:3] == ["gh", "label", "create"]:
            return ""
        if cmd[:3] == [
            "gh",
            "api",
            "repos/owner/repo/issues?state=open&labels=pipeline-failure&per_page=100",
        ]:
            return json.dumps(open_issues)
        if cmd[:3] == ["gh", "api", "repos/owner/repo/issues/7/comments"]:
            return json.dumps({"id": 99})
        if cmd[:3] == ["gh", "api", "repos/owner/repo/issues"]:
            return json.dumps({"number": 8})
        raise AssertionError(f"unexpected command: {cmd}")

    return runner, calls


def _ensure_issue(runner):
    return ensure_failure_issue(
        repo="owner/repo",
        workflow_name="data update",
        conclusion="failure",
        run_url="https://github.com/owner/repo/actions/runs/123",
        run_id="123",
        created_at="2026-07-18T09:00:00Z",
        runner=runner,
    )


def test_existing_open_issue_gets_comment_and_commands_are_injected():
    runner, calls = _issue_runner(
        [
            {
                "number": 7,
                "state": "open",
                "title": "[pipeline-failure] data update",
                "labels": [{"name": "pipeline-failure"}],
            }
        ]
    )

    assert _ensure_issue(runner) == ("commented", 7)
    assert calls[0] == [
        "gh",
        "label",
        "create",
        "pipeline-failure",
        "--repo",
        "owner/repo",
        "--description",
        "Automatic pipeline failure notification",
        "--color",
        "B60205",
        "--force",
    ]
    assert calls[1] == [
        "gh",
        "api",
        "repos/owner/repo/issues?state=open&labels=pipeline-failure&per_page=100",
        "--paginate",
    ]
    assert calls[2][:4] == [
        "gh",
        "api",
        "repos/owner/repo/issues/7/comments",
        "-X",
    ]
    assert "body=" in calls[2][-1]


def test_existing_open_duplicates_are_aggregated_and_closed():
    calls = []

    def runner(cmd):
        calls.append(cmd)
        endpoint = cmd[2] if len(cmd) > 2 else ""
        if cmd[:3] == ["gh", "label", "create"]:
            return ""
        if endpoint.endswith("issues?state=open&labels=pipeline-failure&per_page=100"):
            return json.dumps(
                [
                    {
                        "number": 7,
                        "state": "open",
                        "title": "[pipeline-failure] data update",
                        "labels": [{"name": "pipeline-failure"}],
                        "body": "canonical previous failure",
                    },
                    {
                        "number": 8,
                        "state": "open",
                        "title": "[pipeline-failure] data update",
                        "labels": [{"name": "pipeline-failure"}],
                        "body": "duplicate run 8 failure",
                    },
                    {
                        "number": 9,
                        "state": "open",
                        "title": "[pipeline-failure] data update",
                        "labels": [{"name": "pipeline-failure"}],
                        "body": "duplicate run 9 failure",
                    },
                ]
            )
        if cmd[:2] == ["gh", "api"]:
            return json.dumps({"id": 99})
        raise AssertionError(f"unexpected command: {cmd}")

    assert _ensure_issue(runner) == ("deduplicated", 7)
    assert not any(cmd[:3] == ["gh", "api", "repos/owner/repo/issues"] for cmd in calls)

    canonical_comments = [
        cmd[-1]
        for cmd in calls
        if cmd[:4] == ["gh", "api", "repos/owner/repo/issues/7/comments", "-X"]
    ]
    assert len(canonical_comments) == 3
    assert any(
        "run_url: https://github.com/owner/repo/actions/runs/123" in body
        for body in canonical_comments
    )
    assert any("Issue #8 から失敗情報を集約" in body for body in canonical_comments)
    assert any("Issue #9 から失敗情報を集約" in body for body in canonical_comments)

    for duplicate_number in (8, 9):
        assert any(
            cmd[:4]
            == [
                "gh",
                "api",
                f"repos/owner/repo/issues/{duplicate_number}/comments",
                "-X",
            ]
            and "Issue #7 を正本として失敗情報を集約" in cmd[-1]
            for cmd in calls
        )
        assert [
            "gh",
            "api",
            f"repos/owner/repo/issues/{duplicate_number}",
            "-X",
            "PATCH",
            "-f",
            "state=closed",
            "-f",
            "state_reason=not_planned",
        ] in calls


def test_no_open_issue_creates_new_issue():
    runner, calls = _issue_runner([])

    assert _ensure_issue(runner) == ("created", 8)
    create_call = calls[2]
    assert create_call[:4] == ["gh", "api", "repos/owner/repo/issues", "-X"]
    assert "title=[pipeline-failure] data update" in create_call
    assert "labels[]=pipeline-failure" in create_call


def test_created_issue_loses_race_then_comments_canonical_and_closes_duplicate():
    calls = []
    issue_list_count = 0

    def runner(cmd):
        nonlocal issue_list_count
        calls.append(cmd)
        endpoint = cmd[2] if len(cmd) > 2 else ""
        if cmd[:3] == ["gh", "label", "create"]:
            return ""
        if endpoint.endswith("issues?state=open&labels=pipeline-failure&per_page=100"):
            issue_list_count += 1
            if issue_list_count == 1:
                return "[]"
            return json.dumps(
                [
                    {
                        "number": 7,
                        "state": "open",
                        "title": "[pipeline-failure] data update",
                        "labels": [{"name": "pipeline-failure"}],
                        "body": "run 7 failure",
                    },
                    {
                        "number": 8,
                        "state": "open",
                        "title": "[pipeline-failure] data update",
                        "labels": [{"name": "pipeline-failure"}],
                        "body": "run 8 failure",
                    },
                ]
            )
        if cmd[:3] == ["gh", "api", "repos/owner/repo/issues"]:
            return json.dumps({"number": 8})
        if cmd[:2] == ["gh", "api"]:
            return json.dumps({"id": 99})
        raise AssertionError(f"unexpected command: {cmd}")

    assert _ensure_issue(runner) == ("deduplicated", 7)

    assert any(
        cmd[:4] == ["gh", "api", "repos/owner/repo/issues/7/comments", "-X"]
        and "Issue #8 から失敗情報を集約" in cmd[-1]
        and "run 8 failure" in cmd[-1]
        for cmd in calls
    )
    assert any(
        cmd[:4] == ["gh", "api", "repos/owner/repo/issues/8/comments", "-X"]
        and "Issue #7 を正本として失敗情報を集約" in cmd[-1]
        for cmd in calls
    )
    assert [
        "gh",
        "api",
        "repos/owner/repo/issues/8",
        "-X",
        "PATCH",
        "-f",
        "state=closed",
        "-f",
        "state_reason=not_planned",
    ] in calls


def test_created_canonical_issue_closes_all_higher_number_duplicates():
    calls = []
    issue_list_count = 0

    def runner(cmd):
        nonlocal issue_list_count
        calls.append(cmd)
        endpoint = cmd[2] if len(cmd) > 2 else ""
        if cmd[:3] == ["gh", "label", "create"]:
            return ""
        if endpoint.endswith("issues?state=open&labels=pipeline-failure&per_page=100"):
            issue_list_count += 1
            if issue_list_count == 1:
                return "[]"
            return json.dumps(
                [
                    {
                        "number": 7,
                        "state": "open",
                        "title": "[pipeline-failure] data update",
                        "labels": [{"name": "pipeline-failure"}],
                        "body": "canonical run failure",
                    },
                    {
                        "number": 8,
                        "state": "open",
                        "title": "[pipeline-failure] data update",
                        "labels": [{"name": "pipeline-failure"}],
                        "body": "duplicate run 8 failure",
                    },
                    {
                        "number": 9,
                        "state": "open",
                        "title": "[pipeline-failure] data update",
                        "labels": [{"name": "pipeline-failure"}],
                        "body": "duplicate run 9 failure",
                    },
                ]
            )
        if cmd[:3] == ["gh", "api", "repos/owner/repo/issues"]:
            return json.dumps({"number": 7})
        if cmd[:2] == ["gh", "api"]:
            return json.dumps({"id": 99})
        raise AssertionError(f"unexpected command: {cmd}")

    assert _ensure_issue(runner) == ("deduplicated", 7)

    canonical_comments = [
        cmd[-1]
        for cmd in calls
        if cmd[:4] == ["gh", "api", "repos/owner/repo/issues/7/comments", "-X"]
    ]
    assert len(canonical_comments) == 2
    assert any("Issue #8 から失敗情報を集約" in body for body in canonical_comments)
    assert any("Issue #9 から失敗情報を集約" in body for body in canonical_comments)

    for duplicate_number in (8, 9):
        assert any(
            cmd[:4]
            == [
                "gh",
                "api",
                f"repos/owner/repo/issues/{duplicate_number}/comments",
                "-X",
            ]
            and "Issue #7 を正本として失敗情報を集約" in cmd[-1]
            for cmd in calls
        )
        assert [
            "gh",
            "api",
            f"repos/owner/repo/issues/{duplicate_number}",
            "-X",
            "PATCH",
            "-f",
            "state=closed",
            "-f",
            "state_reason=not_planned",
        ] in calls


def test_cancelled_skips_mail_and_github():
    def unexpected(*args, **kwargs):
        raise AssertionError("notification must be skipped")

    result = notify_failure(
        repo="owner/repo",
        workflow_name="data update",
        conclusion="cancelled",
        run_url="https://example.invalid/run",
        run_id="123",
        created_at="2026-07-18T09:00:00Z",
        runner=unexpected,
        mail_sender=unexpected,
    )

    assert result == 0


def test_only_both_notification_failures_return_nonzero():
    def failed(*args, **kwargs):
        raise RuntimeError("failed")

    common = {
        "repo": "owner/repo",
        "workflow_name": "data update",
        "conclusion": "failure",
        "run_url": "https://example.invalid/run",
        "run_id": "123",
        "created_at": "2026-07-18T09:00:00Z",
    }

    issue_runner, _ = _issue_runner([])

    assert notify_failure(**common, runner=failed, mail_sender=lambda *_: None) == 0
    assert notify_failure(**common, runner=issue_runner, mail_sender=failed) == 0
    assert notify_failure(**common, runner=failed, mail_sender=failed) == 1


def test_send_failure_mail_passes_subject_and_body_file_to_send_gmail(monkeypatch):
    captured = {}

    def fake_main():
        captured["argv"] = list(sys.argv)
        captured["body"] = Path(sys.argv[4]).read_text(encoding="utf-8")
        return 0

    monkeypatch.setattr(nf.send_gmail, "main", fake_main)
    original_argv = list(sys.argv)

    nf.send_failure_mail("件名", "本文")

    assert captured["argv"][1:4] == ["--subject", "件名", "--body"]
    assert captured["body"] == "本文"
    assert sys.argv == original_argv


def test_send_failure_mail_raises_on_nonzero_result(monkeypatch):
    monkeypatch.setattr(nf.send_gmail, "main", lambda: 2)

    with pytest.raises(RuntimeError, match="send_gmail failed: 2"):
        nf.send_failure_mail("s", "b")


def test_send_failure_mail_converts_system_exit_and_restores_argv(monkeypatch):
    def exiting():
        raise SystemExit("GMAIL_ADDRESS 未設定")

    monkeypatch.setattr(nf.send_gmail, "main", exiting)
    original_argv = list(sys.argv)

    with pytest.raises(RuntimeError, match="GMAIL_ADDRESS 未設定"):
        nf.send_failure_mail("s", "b")

    assert sys.argv == original_argv


_CLI_ARGS = [
    "--workflow-name",
    "data update",
    "--conclusion",
    "failure",
    "--run-url",
    "https://example.invalid/run",
    "--run-id",
    "123",
    "--created-at",
    "2026-07-18T09:00:00Z",
]


def test_parse_args_requires_repo(monkeypatch):
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)

    with pytest.raises(SystemExit):
        nf.parse_args(_CLI_ARGS)


def test_parse_args_falls_back_to_repository_env(monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")

    assert nf.parse_args(_CLI_ARGS).repo == "owner/repo"


def test_main_forwards_arguments_to_notify_failure(monkeypatch):
    captured = {}

    def fake_notify(**kwargs):
        captured.update(kwargs)
        return 0

    monkeypatch.setattr(nf, "notify_failure", fake_notify)

    assert nf.main([*_CLI_ARGS, "--repo", "owner/repo"]) == 0
    assert captured == {
        "repo": "owner/repo",
        "workflow_name": "data update",
        "conclusion": "failure",
        "run_url": "https://example.invalid/run",
        "run_id": "123",
        "created_at": "2026-07-18T09:00:00Z",
    }


def test_send_failure_mail_passes_optional_html_body(monkeypatch):
    captured = {}

    def fake_main():
        captured["argv"] = list(sys.argv)
        captured["html"] = Path(sys.argv[6]).read_text(encoding="utf-8")
        return 0

    monkeypatch.setattr(nf.send_gmail, "main", fake_main)

    nf.send_failure_mail("件名", "本文", "<p>本文</p>")

    assert captured["argv"][5] == "--html-body"
    assert captured["html"] == "<p>本文</p>"


def test_failure_mail_html_puts_workflow_and_run_link_first():
    captured = []
    notify_failure(
        repo="owner/repo",
        workflow_name="auto review merge",
        conclusion="failure",
        run_url="https://github.com/owner/repo/actions/runs/123",
        run_id="123",
        created_at="2026-10-15T13:54:38Z",
        runner=lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("skip")),
        mail_sender=lambda subject, body, html: captured.append((body, html)),
    )

    body, html = captured[0]
    assert "- workflow: auto review merge" in body
    page = html.split("<body", 1)[1]
    assert page.index("auto review merge: failure") < page.index(
        "実行ID（run_id）: 123"
    )
    assert 'href="https://github.com/owner/repo/actions/runs/123"' in page
    assert 'class="audit-card"' in page


def test_operation_notices_render_with_standard_library_only():
    # notify failure は依存を導入せず python3 で動くため、通知 HTML は標準ライブラリだけで作る。
    code = textwrap.dedent(
        """
        import sys

        class BlockThirdParty:
            def find_spec(self, name, path=None, target=None):
                top = name.split(".")[0]
                if top not in sys.stdlib_module_names and top != "ms_data":
                    raise ImportError(f"third-party module blocked: {name}")

        sys.meta_path.insert(0, BlockThirdParty())
        from ms_data.gh.notify_failure import build_failure_notice
        from ms_data.gh.notify_review_stop import build_notice
        from ms_data.notify.notice_html import render_notice_html

        failure = render_notice_html(build_failure_notice(
            workflow_name="data update", conclusion="failure",
            run_url="https://github.com/o/r/actions/runs/1", run_id="1",
            created_at="2026-10-21T00:00:00Z",
        ))
        stop = render_notice_html(build_notice(
            stop_reason="findings", pr_number=1, pr_url="https://github.com/o/r/pull/1",
            report_date="20261021", run_url="https://github.com/o/r/actions/runs/1",
            findings=[{"path": "a.py", "line": 1, "body": "**要点**"}],
        ))
        assert 'style="' in failure and "要点" in stop
        """
    )
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
    )


def test_failure_mail_is_sent_as_text_when_html_rendering_fails(monkeypatch):
    captured = []

    def broken(_notice):
        raise RuntimeError("render failed")

    monkeypatch.setattr(nf, "render_notice_html", broken)
    notify_failure(
        repo="owner/repo",
        workflow_name="data update",
        conclusion="failure",
        run_url="https://example.invalid/run",
        run_id="1",
        created_at="2026-10-21T00:00:00Z",
        runner=lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("skip")),
        mail_sender=lambda subject, body, html: captured.append((body, html)),
    )

    assert captured and captured[0][1] is None
    assert "- workflow: data update" in captured[0][0]
