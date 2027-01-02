"""GitHubClient（gh_json.subprocess.run パッチ）と関数単位（FakeGitHubClient）のテスト。"""

import json
from types import SimpleNamespace

import pytest

from ms_data.gh import gh_json
from ms_data.gh.review import auto_review_merge
from ms_data.gh.review.argtypes import GITHUB_ACTIONS_BOT
from ms_data.gh.review.auto_review_markers import retry_marker, review_marker
from ms_data.gh.review.auto_review_merge import (
    GitHubClient,
    collect_review_metrics,
    ensure_review_comment,
)

from auto_review_helpers import (
    CODEX_BOT,
    HEAD_SHA,
    PAT_LOGIN,
    bot_comment,
    codex_review,
    review_thread_node,
    review_threads_payload,
)


def _patch_gh_run(monkeypatch, stdout: str) -> list[list[str]]:
    captured: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        captured.append(cmd)
        return SimpleNamespace(stdout=stdout)

    monkeypatch.setattr(gh_json.subprocess, "run", fake_run)
    return captured


def test_api_json_builds_get_command(monkeypatch):
    captured = _patch_gh_run(monkeypatch, '[{"id": 1}]')
    client = GitHubClient("owner/repo")
    result = client.api_json(
        "repos/owner/repo/pulls",
        paginate=True,
        headers=["Accept: application/vnd.github+json"],
    )

    assert captured[0] == [
        "gh",
        "api",
        "repos/owner/repo/pulls",
        "--paginate",
        "-H",
        "Accept: application/vnd.github+json",
    ]
    assert result == [{"id": 1}]


def test_api_json_post_with_fields(monkeypatch):
    captured = _patch_gh_run(monkeypatch, '{"id": 5}')
    client = GitHubClient("owner/repo")
    result = client.post_issue_comment("97", "hello")

    assert captured[0] == [
        "gh",
        "api",
        "repos/owner/repo/issues/97/comments",
        "-X",
        "POST",
        "-f",
        "body=hello",
    ]
    assert result == {"id": 5}


def test_resolved_review_comment_ids_uses_paged_graphql(monkeypatch):
    captured: list[list[str]] = []
    pages = [
        review_threads_payload(
            [review_thread_node("t1", [11], resolved=True)],
            has_next=True,
            cursor="c1",
        ),
        review_threads_payload([review_thread_node("t2", [12], resolved=True)]),
    ]

    def fake_run(cmd, **kwargs):
        captured.append(cmd)
        return SimpleNamespace(stdout=json.dumps(pages[len(captured) - 1]))

    monkeypatch.setattr(gh_json.subprocess, "run", fake_run)
    client = GitHubClient("owner/repo")
    assert client.resolved_review_comment_ids("231") == {"11", "12"}
    assert len(captured) == 2
    assert captured[0][:4] == ["gh", "api", "graphql", "-X"]
    first_query = captured[0][-1]
    second_query = captured[1][-1]
    assert first_query.startswith("query=")
    assert "after:" not in first_query
    assert 'after:"c1"' in second_query


def test_api_json_parses_paginated_stream(monkeypatch):
    _patch_gh_run(monkeypatch, '[{"id": 1}]\n[{"id": 2}]')
    client = GitHubClient("owner/repo")

    assert client.issue_comments("97") == [{"id": 1}, {"id": 2}]


def test_issue_comment_fetches_detail(monkeypatch):
    captured = _patch_gh_run(monkeypatch, '{"id": 42}')
    client = GitHubClient("owner/repo")

    assert client.issue_comment("42") == {"id": 42}
    assert captured[0] == ["gh", "api", "repos/owner/repo/issues/comments/42"]


# ---------------------------------------------------------------------------
# 層B: 関数単位（FakeGitHubClient）
# ---------------------------------------------------------------------------


def test_ensure_review_comment_posts_when_missing(fake_gh):
    marker = review_marker(HEAD_SHA)
    comment_id, created_at, created_new = ensure_review_comment(
        client=fake_gh, pr_number="97", marker=marker
    )

    assert created_new is True
    assert comment_id == "1000"
    assert created_at == "2026-05-31T10:00:00Z"
    assert len(fake_gh.posted_comments) == 1
    body = fake_gh.posted_comments[0][1]
    assert body.startswith("@codex review")
    assert marker in body


@pytest.mark.parametrize(
    ("marker", "comment_id", "login", "created_at", "allowed_logins"),
    [
        pytest.param(
            review_marker(HEAD_SHA),
            42,
            GITHUB_ACTIONS_BOT,
            "2026-05-31T09:00:00Z",
            None,
            id="bot-review-marker",
        ),
        pytest.param(
            retry_marker(2, HEAD_SHA),
            77,
            PAT_LOGIN,
            "2026-05-31T09:30:00Z",
            {GITHUB_ACTIONS_BOT, PAT_LOGIN},
            id="pat-retry-marker",
        ),
    ],
)
def test_ensure_review_comment_reuses_existing(
    fake_gh, marker, comment_id, login, created_at, allowed_logins
):
    fake_gh.responses["/issues/97/comments"] = [
        bot_comment(
            f"@codex review\n\n{marker}",
            comment_id=comment_id,
            login=login,
            created_at=created_at,
        )
    ]
    fake_gh.responses[f"/issues/comments/{comment_id}"] = {
        "id": comment_id,
        "created_at": created_at,
    }

    kwargs = {"allowed_logins": allowed_logins} if allowed_logins is not None else {}
    got_id, got_created_at, created_new = ensure_review_comment(
        client=fake_gh, pr_number="97", marker=marker, **kwargs
    )

    assert created_new is False
    assert got_id == str(comment_id)
    assert got_created_at == created_at
    assert fake_gh.posted_comments == []


def test_collect_review_metrics_aggregates_reactions_across_triggers(fake_gh):
    fake_gh.responses["/pulls/97/reviews"] = [codex_review()]
    fake_gh.responses["/issues/comments/10/reactions"] = [
        {"user": {"login": CODEX_BOT}, "content": "+1"}
    ]
    fake_gh.responses["/issues/comments/11/reactions"] = [
        {"user": {"login": CODEX_BOT}, "content": "+1"}
    ]

    metrics = collect_review_metrics(
        client=fake_gh,
        pr_number="97",
        head_sha=HEAD_SHA,
        trigger_comment_ids=["10", "11"],
        since="2026-05-31T10:00:00Z",
    )

    assert metrics["reaction_count"] == 2
    assert metrics["review_count"] == 1
    assert metrics["merge_ok"] is True


def test_post_codex_trigger_comment_uses_token_runner(monkeypatch):
    captured = {}

    def run_gh(cmd, *, env_overrides=None):
        captured["runner"] = (cmd, env_overrides)
        return '{"id": 10}'

    def api(endpoint, **kwargs):
        captured["endpoint"] = endpoint
        captured["kwargs"] = kwargs
        return {"id": 10, "raw": kwargs["runner"](["gh", "api", endpoint])}

    monkeypatch.setenv("CODEX_TRIGGER_TOKEN", " pat-token ")
    monkeypatch.setattr(auto_review_merge, "run_gh", run_gh)
    monkeypatch.setattr(auto_review_merge, "gh_api_json", api)

    result = auto_review_merge.post_codex_trigger_comment(
        repo="owner/repo", pr_number="97", body="@codex review"
    )

    assert result["id"] == 10
    assert captured["endpoint"] == "repos/owner/repo/issues/97/comments"
    assert captured["kwargs"]["method"] == "POST"
    assert captured["kwargs"]["fields"] == {"body": "@codex review"}
    assert captured["runner"][1] == {"GH_TOKEN": "pat-token"}


def test_post_codex_trigger_comment_without_token_uses_default_runner(monkeypatch):
    captured = {}

    def api(endpoint, **kwargs):
        captured["endpoint"] = endpoint
        captured["kwargs"] = kwargs
        return {"id": 11}

    monkeypatch.delenv("CODEX_TRIGGER_TOKEN", raising=False)
    monkeypatch.setattr(auto_review_merge, "gh_api_json", api)

    assert auto_review_merge.post_codex_trigger_comment(
        repo="owner/repo", pr_number="97", body="@codex review"
    ) == {"id": 11}
    assert "runner" not in captured["kwargs"]
