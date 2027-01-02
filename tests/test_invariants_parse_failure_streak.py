"""詳細ページの解析失敗の連続判定（repeated_parse_failure）の状態遷移検証。

実コード（scrape_msdata の details）を、取得と解析だけ差し替えて何回も続けて実行し、
URL ごとの取得記録が次の仕様（docs/scraping.md「取得計測と解析失敗の記録」）を
どの実行順でも満たすことを確かめる。

- 前回の記録も今回の記録も解析失敗のときだけ `repeated_parse_failure` が付く
- 同一実行に同じ URL が重複しても 1 回と数える
- 取得失敗・解析省略・解析成功で連続判定がリセットされる
- 今回の対象外の URL は前回の記録をそのまま維持する
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

from hypothesis import event, settings
from hypothesis import strategies as st
from hypothesis.errors import InvalidArgument
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

import ms_data.scraping.scrape_msdata as sm
from ms_data.core import paths
from ms_data.net.cache_http import CacheHTTP
from ms_data.scraping.fetch_state import is_detail_parse_failure

from helpers import write_json

_URLS = [f"https://example.test/ms/{n}" for n in range(1, 4)]

# 取得後に抽出 0 件 / 解析例外 / 取得失敗 / 変更なしで解析省略 / 解析成功
_EMPTY = "empty"
_PARSE_ERROR = "parse_error"
_FETCH_FAILED = "fetch_failed"
_SKIPPED = "skipped"
_PARSED = "parsed"
_OUTCOMES = [_EMPTY, _PARSE_ERROR, _FETCH_FAILED, _SKIPPED, _PARSED]
_PARSE_FAILURES = {_EMPTY, _PARSE_ERROR}

_visits = st.lists(
    st.tuples(st.sampled_from(_URLS), st.sampled_from(_OUTCOMES)),
    min_size=1,
    max_size=6,
)


def _outcome_of(entry: dict[str, Any]) -> str:
    """取得記録から、その実行での結果を読み取る。"""
    if entry["ok"] is True:
        return {"failed": _EMPTY, "skipped": _SKIPPED, "parsed": _PARSED}[
            entry["parse_status"]
        ]
    return {"parse_failed": _PARSE_ERROR, "fetch_failed": _FETCH_FAILED}[
        entry["failure_stage"]
    ]


class ParseFailureStreakStateMachine(RuleBasedStateMachine):
    """details を繰り返し実行したときの、URL ごとの連続解析失敗の状態機械。"""

    def __init__(self) -> None:
        super().__init__()
        self._stack = contextlib.ExitStack()
        workdir = self._stack.enter_context(tempfile.TemporaryDirectory())
        self._stack.callback(os.chdir, os.getcwd())
        os.chdir(workdir)
        self._pending: list[str] = []
        self._stack.enter_context(patch.object(sm, "get_client", object))
        self._stack.enter_context(patch.object(CacheHTTP, "get", self._fetch))
        self._stack.enter_context(patch.object(sm, "parse_details", self._parse))
        # モデル: URL → 直近に対象となった実行の最終結果 / 連続失敗フラグの期待値
        self.last_outcome: dict[str, str] = {}
        self.expected_flag: dict[str, bool] = {}
        self.items: dict[str, dict[str, Any]] = {}

    def teardown(self) -> None:
        self._stack.close()

    @staticmethod
    def _record_event(name: str) -> None:
        # 手書きシナリオから直接呼ぶときは Hypothesis の実行外なので記録しない
        with contextlib.suppress(InvalidArgument):
            event(name)

    def _fetch(self, _url: str) -> tuple[str, dict[str, Any]]:
        outcome = self._pending.pop(0)
        if outcome == _FETCH_FAILED:
            raise TimeoutError("timeout")
        return outcome, {"http_status": 200, "semantic_changed": outcome != _SKIPPED}

    @staticmethod
    def _parse(text: str) -> dict[int, dict[str, Any]]:
        if text == _PARSE_ERROR:
            raise ValueError("parse")
        return {1: {"MS名": "テスト機_LV1"}} if text == _PARSED else {}

    @rule(visits=_visits)
    def run_details(self, visits: list[tuple[str, str]]) -> None:
        before = {url: dict(entry) for url, entry in self.items.items()}
        write_json(
            Path("index.json"), [{"url": url, "name": "テスト機"} for url, _ in visits]
        )
        self._pending = [outcome for _, outcome in visits]
        argv = ["details", "--in", "index.json", "--no-network", "--changed-only"]
        assert sm.main(argv) == 0
        assert self._pending == []
        state_path = paths.DETAIL_FETCH_STATE_JSON
        self.items = json.loads(state_path.read_text(encoding="utf-8"))["items"]

        final = dict(visits)  # 同一実行の重複 URL は最後の結果が記録に残る
        for url, outcome in final.items():
            was_failure = self.last_outcome.get(url) in _PARSE_FAILURES
            self.expected_flag[url] = was_failure and outcome in _PARSE_FAILURES
            self.last_outcome[url] = outcome
            if self.expected_flag[url]:
                self._record_event("連続した解析失敗を検出")
            elif was_failure:
                self._record_event("連続判定をリセット")
        if len(final) < len(visits):
            self._record_event("同一実行に重複 URL")

        # 今回の対象外の URL は前回の記録をそのまま維持する
        for url in before.keys() - final.keys():
            assert self.items[url] == before[url]

    @invariant()
    def records_match_model(self) -> None:
        assert self.items.keys() == self.last_outcome.keys()
        for url, entry in self.items.items():
            assert _outcome_of(entry) == self.last_outcome[url]
            # フラグは True か、キーごと無いかのどちらか
            assert entry.get("repeated_parse_failure", False) is self.expected_flag[url]
            assert is_detail_parse_failure(entry) is (
                self.last_outcome[url] in _PARSE_FAILURES
            )

    @invariant()
    def flag_requires_parse_failure(self) -> None:
        for entry in self.items.values():
            if "repeated_parse_failure" in entry:
                assert is_detail_parse_failure(entry)


ParseFailureStreakStateMachine.TestCase.settings = settings(
    max_examples=100, stateful_step_count=8, deadline=None
)
TestParseFailureStreak = ParseFailureStreakStateMachine.TestCase


def test_duplicate_url_in_one_run_counts_once() -> None:
    """初回の実行内で 2 回失敗しても連続とは数えず、次の実行の失敗で初めて付く。"""
    machine = ParseFailureStreakStateMachine()
    try:
        url = _URLS[0]
        machine.run_details([(url, _EMPTY), (url, _PARSE_ERROR)])
        machine.records_match_model()
        assert "repeated_parse_failure" not in machine.items[url]

        machine.run_details([(url, _PARSED), (url, _EMPTY)])
        machine.records_match_model()
        assert machine.items[url]["repeated_parse_failure"] is True
    finally:
        machine.teardown()
