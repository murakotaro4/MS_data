"""review_threads の GraphQL 応答解釈とページ送り上限の異常系テスト。"""

import pytest

from ms_data.gh.review import review_threads as mod


def test_payload_helpers_tolerate_non_dict_values():
    assert mod._payload_data("x") is None
    assert mod._payload_data({"data": {"a": 1}}) == {"a": 1}
    assert mod._payload_data({"a": 1}) == {"a": 1}
    mod._raise_graphql_errors("x")  # 例外なし
    mod._raise_graphql_errors({"errors": []})
    with pytest.raises(RuntimeError, match="boom"):
        mod._raise_graphql_errors({"errors": [{"message": "boom"}, "x"]})
    assert mod._page_info(None) == (False, None)
    assert mod._page_info({"pageInfo": {"hasNextPage": True, "endCursor": ""}}) == (
        False,
        None,
    )
    assert mod._comment_ids("x") == set()
    assert mod._comment_ids(["x", {"databaseId": None}, {"databaseId": 5}]) == {"5"}


def _thread_payload(*, has_next: bool, nodes=None):
    return {
        "data": {
            "repository": {
                "pullRequest": {
                    "reviewThreads": {
                        "nodes": nodes or [],
                        "pageInfo": {"hasNextPage": has_next, "endCursor": "c"},
                    }
                }
            }
        }
    }


def test_fetch_resolved_ids_raises_when_threads_pagination_never_ends():
    calls = []

    def graphql(query):
        calls.append(query)
        return _thread_payload(has_next=True)

    with pytest.raises(RuntimeError, match="MAX_REVIEW_THREAD_PAGES"):
        mod.fetch_resolved_review_comment_ids(
            owner="o", name="r", pr_number=1, graphql=graphql
        )
    assert len(calls) == mod.MAX_REVIEW_THREAD_PAGES


def test_fetch_resolved_ids_raises_when_thread_comments_pagination_never_ends():
    thread = {
        "id": "T1",
        "isResolved": True,
        "comments": {
            "nodes": [{"databaseId": 1}],
            "pageInfo": {"hasNextPage": True, "endCursor": "x"},
        },
    }

    def graphql(query):
        if "T1" in query:
            return {
                "data": {
                    "node": {
                        "comments": {
                            "nodes": [{"databaseId": 2}],
                            "pageInfo": {"hasNextPage": True, "endCursor": "y"},
                        }
                    }
                }
            }
        return _thread_payload(has_next=False, nodes=[thread])

    with pytest.raises(RuntimeError, match="MAX_THREAD_COMMENT_PAGES"):
        mod.fetch_resolved_review_comment_ids(
            owner="o", name="r", pr_number=1, graphql=graphql
        )
