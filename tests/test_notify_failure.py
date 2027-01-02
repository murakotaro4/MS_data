import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from ms_data.gh import issue_upsert
from ms_data.gh import notify_failure as nf
from ms_data.gh.notify_failure import (
    ISSUE_LABEL,
    ISSUE_LABEL_SPEC,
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


def test_ensure_failure_issue_passes_expected_upsert_args(monkeypatch):
    captured = {}

    def fake_ensure_labels(repo, specs, *, runner):
        captured["labels"] = (repo, list(specs), runner)

    def fake_upsert_issue(**kwargs):
        captured["upsert"] = kwargs
        return ("commented", 7)

    monkeypatch.setattr(issue_upsert, "ensure_labels", fake_ensure_labels)
    monkeypatch.setattr(issue_upsert, "upsert_issue", fake_upsert_issue)
    sentinel_runner = lambda cmd: ""  # noqa: E731

    assert _ensure_issue(sentinel_runner) == ("commented", 7)
    assert ISSUE_LABEL_SPEC.name == "pipeline-failure"
    assert ISSUE_LABEL_SPEC.description == "Automatic pipeline failure notification"
    assert ISSUE_LABEL_SPEC.color == "B60205"
    assert captured["labels"] == ("owner/repo", [ISSUE_LABEL_SPEC], sentinel_runner)
    assert captured["upsert"] == {
        "repo": "owner/repo",
        "title": "[pipeline-failure] data update",
        "body": build_failure_details(
            workflow_name="data update",
            conclusion="failure",
            run_url="https://github.com/owner/repo/actions/runs/123",
            run_id="123",
            created_at="2026-07-18T09:00:00Z",
        ),
        "label": ISSUE_LABEL,
        "subject": "失敗情報",
        "runner": sentinel_runner,
    }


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

    def ok_runner(cmd):
        if cmd[:3] == ["gh", "label", "create"]:
            return ""
        if cmd[:2] == ["gh", "api"] and "state=open" in cmd[2]:
            return "[]"
        return '{"number": 8}'

    common = {
        "repo": "owner/repo",
        "workflow_name": "data update",
        "conclusion": "failure",
        "run_url": "https://example.invalid/run",
        "run_id": "123",
        "created_at": "2026-07-18T09:00:00Z",
    }

    assert notify_failure(**common, runner=failed, mail_sender=lambda *_: None) == 0
    assert notify_failure(**common, runner=ok_runner, mail_sender=failed) == 0
    assert notify_failure(**common, runner=failed, mail_sender=failed) == 1


@pytest.mark.parametrize(
    "html",
    [
        pytest.param(None, id="text-only"),
        pytest.param("<p>本文</p>", id="with-html-body"),
    ],
)
def test_send_failure_mail_passes_subject_and_body_files_to_send_gmail(
    monkeypatch, html
):
    captured = {}

    def fake_main():
        captured["argv"] = list(sys.argv)
        captured["body"] = Path(sys.argv[4]).read_text(encoding="utf-8")
        if html is not None:
            captured["html"] = Path(sys.argv[6]).read_text(encoding="utf-8")
        return 0

    monkeypatch.setattr(nf.send_gmail, "main", fake_main)
    original_argv = list(sys.argv)

    nf.send_failure_mail("件名", "本文", html)

    assert captured["argv"][1:4] == ["--subject", "件名", "--body"]
    assert captured["body"] == "本文"
    if html is not None:
        assert captured["argv"][5] == "--html-body"
        assert captured["html"] == html
    else:
        assert "--html-body" not in captured["argv"]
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
        from ms_data.notify.review_stop import build_notice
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
