"""兵装名一覧の差し替え更新（update_weapons）の不変条件（プロパティベーステスト）。

`data/weapons.json` は毎日の差分取得で「HTML がある機体だけ差し替える」ため、
読み直せなかった機体の行を壊さないこと・大量削除しないことが安全条件になる。
個別ケースは `tests/test_weapons.py`、ここでは機体の状態の全組み合わせで確かめる。
"""

from __future__ import annotations

import copy
import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from ms_data.net.cache_http import url_to_slug
from ms_data.pipeline import update_weapons as uw

# index から消えた機体が削除上限（最低 5 件）を超える場合まで生成できる数にする
_MS_POOL = [f"機体{i:02d}" for i in range(14)]
_WEAPON_NAMES = st.sampled_from(
    ["ザク・マシンガン", "ビーム・ライフル", "ヒート・ホーク", "頭部バルカン", "盾"]
)
_PAGE_STATES = st.sampled_from(["none", "ok", "empty", "bad_status"])


@dataclass(frozen=True)
class _Ms:
    """1 機体の入力状態。"""

    name: str
    in_index: bool
    in_msdata: bool
    existing: tuple[str, ...]  # 既存の兵装名（空 = weapons.json に行が無い）
    page: (
        str  # none: HTML なし / ok: 兵装あり / empty: 兵装を読めない / bad_status: 403
    )
    page_weapons: tuple[str, ...]

    @property
    def url(self) -> str:
        return f"https://w.atwiki.jp/battle-operation2/pages/{self.name[2:]}.html"

    @property
    def refreshable(self) -> bool:
        """このページの兵装で行を差し替えてよい機体か。"""
        return self.in_index and self.in_msdata and self.page == "ok"


def _ms_st(name: str) -> st.SearchStrategy[_Ms]:
    names = st.lists(_WEAPON_NAMES, unique=True, max_size=3).map(tuple)
    return st.builds(
        _Ms,
        name=st.just(name),
        in_index=st.booleans(),
        in_msdata=st.booleans(),
        existing=names,
        page=_PAGE_STATES,
        page_weapons=names.filter(bool),
    )


def _fleet_st() -> st.SearchStrategy[list[_Ms]]:
    return st.lists(
        st.sampled_from(_MS_POOL), unique=True, min_size=1, max_size=len(_MS_POOL)
    ).flatmap(lambda names: st.tuples(*(_ms_st(n) for n in names)).map(list))


def _page_html(weapons: tuple[str, ...]) -> str:
    rows = "".join(f"<tr><th>{w}</th><td>LV1</td></tr>" for w in weapons)
    return (
        '<h2 id="pagetitle">機体</h2><h2>主兵装</h2>'
        '<div id="table_weapon"><table>'
        "<thead><tr><th>武器名</th><th>LV</th></tr></thead>"
        f"{rows}</table></div><h2>スキル情報</h2>"
    )


def _existing_rows(ms: _Ms) -> list[dict[str, Any]]:
    # 読み直した行（主兵装）と区別できるよう、既存の行は副兵装・LV9 にする
    return [
        {
            "ms_name": ms.name,
            "kind": "副兵装",
            "name": name,
            "levels": [9],
            "wiki_url": ms.url,
        }
        for name in ms.existing
    ]


def _page_rows(ms: _Ms) -> list[dict[str, Any]]:
    return [
        {
            "ms_name": ms.name,
            "kind": "主兵装",
            "name": name,
            "levels": [1],
            "wiki_url": ms.url,
        }
        for name in ms.page_weapons
    ]


def _run(
    fleet: list[_Ms], existing: list[dict[str, Any]] | None = None
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """fleet の状態を index / HTML キャッシュ / 既存一覧に展開して更新する。"""
    if existing is None:
        existing = [row for ms in fleet for row in _existing_rows(ms)]
    with tempfile.TemporaryDirectory() as tmp:
        html_dir = Path(tmp)
        for ms in fleet:
            if ms.page == "none":
                continue
            slug = url_to_slug(ms.url)
            html = _page_html(ms.page_weapons if ms.page != "empty" else ())
            (html_dir / f"{slug}.html").write_text(html, encoding="utf-8")
            status = 403 if ms.page == "bad_status" else 200
            (html_dir / f"{slug}.meta.json").write_text(
                json.dumps({"url": ms.url, "http_status": status}), encoding="utf-8"
            )
        return uw.update_weapons(
            index=[{"name": ms.name, "url": ms.url} for ms in fleet if ms.in_index],
            html_dir=html_dir,
            existing=existing,
            known_ms={ms.name for ms in fleet if ms.in_msdata},
        )


def _by_ms(records: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        out.setdefault(rec["ms_name"], []).append(rec)
    return out


@given(fleet=_fleet_st())
def test_rows_are_replaced_per_ms_or_kept_untouched(fleet: list[_Ms]) -> None:
    """index にある機体の行は、機体単位で「読み直し」か「既存のまま」のどちらか。

    読み直すのは msData.json にあり、正常取得（200）のページから兵装を読めた機体だけ。
    それ以外（HTML なし・兵装を読めない・403・msData.json に無い）は既存の行を
    1 行も増減・変更しない。
    """
    records, _ = _run(fleet)
    by_ms = _by_ms(records)
    for ms in fleet:
        if not ms.in_index:
            continue
        expected = _page_rows(ms) if ms.refreshable else _existing_rows(ms)
        assert by_ms.get(ms.name, []) == expected


@given(fleet=_fleet_st())
def test_removal_is_all_or_nothing_within_limit(fleet: list[_Ms]) -> None:
    """index から消えた機体の削除は上限内なら全件、超えたら 1 件も消さない。"""
    records, stats = _run(fleet)
    by_ms = _by_ms(records)
    existing_ms = [ms for ms in fleet if ms.existing]
    missing = sorted(ms.name for ms in existing_ms if not ms.in_index)
    allowed = max(uw.REMOVAL_MIN_ALLOWED, int(len(existing_ms) * uw.REMOVAL_MAX_RATIO))

    assert sorted(stats["removed_ms"] + stats["removal_skipped"]) == missing
    assert not (stats["removed_ms"] and stats["removal_skipped"])
    assert len(stats["removed_ms"]) <= allowed
    if len(missing) > allowed:
        assert stats["removed_ms"] == []
    for ms in existing_ms:
        if ms.in_index:
            continue
        if ms.name in stats["removed_ms"]:
            assert ms.name not in by_ms
        else:
            assert by_ms[ms.name] == _existing_rows(ms)


@given(fleet=_fleet_st())
def test_output_never_invents_ms_and_stats_add_up(fleet: list[_Ms]) -> None:
    """出力の機体は入力由来に限られ、集計は出力と食い違わない。"""
    before = [row for ms in fleet for row in _existing_rows(ms)]
    existing = copy.deepcopy(before)
    records, stats = _run(fleet, existing)
    by_ms = _by_ms(records)
    indexed = [ms for ms in fleet if ms.in_index]

    # 入力の一覧は書き換えない
    assert existing == before
    # 機体名順に並び、同じ機体の行は連続する
    names = [rec["ms_name"] for rec in records]
    assert names == sorted(names)
    # index にも既存一覧にも無い機体は出力に現れない
    assert set(by_ms) <= {ms.name for ms in fleet if ms.in_index or ms.existing}
    # msData.json に無い機体のページ由来の行（主兵装）は配らない
    for ms in fleet:
        if not ms.in_msdata:
            assert all(rec["kind"] == "副兵装" for rec in by_ms.get(ms.name, []))

    assert stats["record_count"] == len(records)
    assert stats["ms_count"] == len(by_ms)
    assert stats["index_count"] == len(indexed)
    assert stats["refreshed_count"] == sum(ms.refreshable for ms in indexed)
    assert stats["kept_count"] == sum(
        bool(ms.existing) and not ms.refreshable for ms in indexed
    )
    assert stats["ms_count"] == (
        stats["refreshed_count"] + stats["kept_count"] + len(stats["removal_skipped"])
    )
    assert sorted(stats["not_in_msdata"]) == sorted(
        ms.name for ms in indexed if not ms.in_msdata and ms.page in ("ok", "empty")
    )
    assert sorted(stats["empty_kept"]) == sorted(
        ms.name for ms in indexed if ms.in_msdata and ms.page == "empty"
    )


@given(fleet=_fleet_st())
def test_update_is_idempotent(fleet: list[_Ms]) -> None:
    """同じ index・HTML でもう一度更新しても一覧は変わらない（差分なしの日に PR を作らない）。"""
    first, _ = _run(fleet)
    second, stats = _run(fleet, copy.deepcopy(first))
    assert second == first
    assert uw.dump_weapons(second) == uw.dump_weapons(first)
    # 1 回目で削除した機体は 2 回目の削除対象に残らない
    assert stats["removed_ms"] == [] or stats["removal_skipped"] == []


@given(fleet=_fleet_st())
def test_dump_round_trips_one_record_per_line(fleet: list[_Ms]) -> None:
    """書き出しは JSON として読み戻せ、兵装 1 件 = 1 行を保つ。"""
    records, _ = _run(fleet)
    text = uw.dump_weapons(records)
    assert json.loads(text) == records
    assert text.endswith("\n")
    if records:
        assert len(text.splitlines()) == len(records) + 2
