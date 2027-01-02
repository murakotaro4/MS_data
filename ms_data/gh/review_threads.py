"""PR の解決済みレビュースレッドを GitHub GraphQL でページ送り取得し、解決済みコメント ID を集める。"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

REVIEW_THREADS_PAGE_SIZE = 100
REVIEW_THREAD_COMMENTS_PAGE_SIZE = 100
MAX_REVIEW_THREAD_PAGES = 50
MAX_THREAD_COMMENT_PAGES = 20


def _as_dict(value: Any) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


def _payload_data(payload: Any) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if isinstance(data, dict):
        return data
    return payload


def _raise_graphql_errors(payload: Any) -> None:
    if not isinstance(payload, dict):
        return
    errors = payload.get("errors")
    if not isinstance(errors, list) or not errors:
        return
    messages = [
        str(item.get("message") or "unknown")
        for item in errors
        if isinstance(item, dict)
    ]
    raise RuntimeError("GitHub GraphQL errors: " + "; ".join(messages or ["unknown"]))


def _page_info(connection: Any) -> tuple[bool, str | None]:
    info = _as_dict((_as_dict(connection) or {}).get("pageInfo"))
    if info is None:
        return False, None
    cursor = info.get("endCursor")
    if not (isinstance(cursor, str) and cursor) or not info.get("hasNextPage"):
        return False, None
    return True, cursor


def _comment_ids(nodes: Any) -> set[str]:
    ids: set[str] = set()
    if not isinstance(nodes, list):
        return ids
    for comment in nodes:
        if not isinstance(comment, dict) or comment.get("databaseId") is None:
            continue
        ids.add(str(comment["databaseId"]))
    return ids


def _review_threads_connection(payload: Any) -> dict[str, Any] | None:
    data = _payload_data(payload)
    repository = _as_dict(data.get("repository") if data else None)
    pull = _as_dict(repository.get("pullRequest") if repository else None)
    return _as_dict(pull.get("reviewThreads") if pull else None)


def _node_comments_connection(payload: Any) -> dict[str, Any] | None:
    data = _payload_data(payload)
    node = _as_dict(data.get("node") if data else None)
    return _as_dict(node.get("comments") if node else None)


def review_threads_graphql_query(
    owner: str, name: str, pr_number: int, cursor: str | None = None
) -> str:
    after = f",after:{json.dumps(cursor)}" if cursor else ""
    return (
        "query{repository(owner:"
        + json.dumps(owner)
        + ",name:"
        + json.dumps(name)
        + "){pullRequest(number:"
        + str(int(pr_number))
        + "){reviewThreads(first:"
        + str(REVIEW_THREADS_PAGE_SIZE)
        + after
        + "){pageInfo{hasNextPage endCursor}nodes{id isResolved "
        "comments(first:"
        + str(REVIEW_THREAD_COMMENTS_PAGE_SIZE)
        + "){pageInfo{hasNextPage endCursor}nodes{databaseId}}}}}}}"
    )


def thread_comments_graphql_query(thread_id: str, cursor: str) -> str:
    return (
        "query{node(id:"
        + json.dumps(thread_id)
        + "){... on PullRequestReviewThread{comments(first:"
        + str(REVIEW_THREAD_COMMENTS_PAGE_SIZE)
        + ",after:"
        + json.dumps(cursor)
        + "){pageInfo{hasNextPage endCursor}nodes{databaseId}}}}}"
    )


def _fetch_remaining_thread_comments(
    graphql: Callable[[str], Any], thread_id: str, cursor: str
) -> set[str]:
    ids: set[str] = set()
    for _ in range(MAX_THREAD_COMMENT_PAGES):
        payload = graphql(thread_comments_graphql_query(thread_id, cursor))
        _raise_graphql_errors(payload)
        comments = _node_comments_connection(payload)
        ids.update(_comment_ids(comments.get("nodes") if comments else None))
        has_next, next_cursor = _page_info(comments)
        if not has_next or next_cursor is None:
            return ids
        cursor = next_cursor
    raise RuntimeError(
        "review thread comments pagination exceeded MAX_THREAD_COMMENT_PAGES"
    )


def fetch_resolved_review_comment_ids(
    *,
    owner: str,
    name: str,
    pr_number: int,
    graphql: Callable[[str], Any],
) -> set[str]:
    """reviewThreads を pageInfo で辿り、解決済みコメント ID を集める。"""
    ids: set[str] = set()
    cursor: str | None = None
    for _ in range(MAX_REVIEW_THREAD_PAGES):
        payload = graphql(review_threads_graphql_query(owner, name, pr_number, cursor))
        _raise_graphql_errors(payload)
        threads = _review_threads_connection(payload)
        nodes = threads.get("nodes") if threads else None
        if isinstance(nodes, list):
            for thread in nodes:
                if not isinstance(thread, dict) or not thread.get("isResolved"):
                    continue
                comments = _as_dict(thread.get("comments")) or {}
                ids.update(_comment_ids(comments.get("nodes")))
                has_more, comment_cursor = _page_info(comments)
                thread_id = thread.get("id")
                if (
                    has_more
                    and isinstance(thread_id, str)
                    and thread_id
                    and comment_cursor
                ):
                    ids.update(
                        _fetch_remaining_thread_comments(
                            graphql, thread_id, comment_cursor
                        )
                    )
        has_next, cursor = _page_info(threads)
        if not has_next:
            return ids
    raise RuntimeError("reviewThreads pagination exceeded MAX_REVIEW_THREAD_PAGES")
