import argparse
import json
from pathlib import Path
from typing import Any

import pytest

import ms_data.scraping.scrape_msdata as sm
from ms_data.scraping.change_detection import (
    find_latest_provenance,
    select_changed_index_items,
)
from ms_data.scraping.index_page import parse_index
from ms_data.scraping.text_values import parse_iso_datetime

from helpers import write_json


def _page_url(page_id: int) -> str:
    return f"https://w.atwiki.jp/battle-operation2/pages/{page_id}.html"


def _index_item(
    name: str,
    page_id: int,
    *,
    cost: int | None = 300,
    attr: str | None = "汎用",
    age_days: int = 30,
) -> dict[str, Any]:
    return {
        "name": name,
        "url": _page_url(page_id),
        "cost": cost,
        "属性": attr,
        "updated_age_text": f"{age_days}d",
        "updated_age_seconds": age_days * 86400,
    }


def _msdata_entry(
    page_id: int, *, cost: int = 300, attr: str = "汎用"
) -> dict[str, Any]:
    return {"cost": cost, "attr": attr, "wiki_url": _page_url(page_id)}


def _msdata_record(
    name: str, page_id: int, *, cost: int = 300, attr: str = "汎用"
) -> dict[str, Any]:
    return {
        "MS名": f"{name}_LV1",
        "コスト": cost,
        "属性": attr,
        "wiki_url": _page_url(page_id),
    }


def _fetch_state(page_timestamps: dict[int, str]) -> dict[str, dict[str, str]]:
    return {_page_url(pid): {"fetched_at": ts} for pid, ts in page_timestamps.items()}


def _select_changed(
    items: list[dict[str, Any]],
    *,
    now: str,
    previous_generated_at: str | None = None,
    previous_msdata_index: dict[str, dict[str, Any]] | None = None,
    freshness_window_seconds: int = 3600,
    min_age_coverage: float = 0.95,
    **kwargs: Any,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    return select_changed_index_items(
        items,
        previous_generated_at=(
            parse_iso_datetime(previous_generated_at)
            if previous_generated_at is not None
            else None
        ),
        previous_msdata_index=previous_msdata_index or {},
        now=parse_iso_datetime(now),
        freshness_window_seconds=freshness_window_seconds,
        min_age_coverage=min_age_coverage,
        **kwargs,
    )


def _run_cmd_detect_changed(
    tmp_path: Path,
    items: list[dict[str, Any]],
    *,
    msdata: list[dict[str, Any]] | None = None,
    provenance: dict[str, Any] | str | None = None,
    explicit_provenance: bool = False,
    detail_fetch_state: dict[int, str] | None = None,
    now: str = "2026-03-07T14:47:11Z",
    revalidate: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    cache = tmp_path / "cache"
    reports_dir = tmp_path / "reports"
    index_path, out_path, meta_path = (
        cache / "index.json",
        cache / "index_changed.json",
        cache / "index_changed_meta.json",
    )
    msdata_path = tmp_path / "msData.json"
    write_json(index_path, items)
    write_json(msdata_path, msdata or [])

    previous_provenance = ""
    if provenance is not None:
        prov_path = reports_dir / "provenance_20260305.json"
        if isinstance(provenance, str):
            prov_path.parent.mkdir(parents=True, exist_ok=True)
            prov_path.write_text(provenance, encoding="utf-8")
        else:
            write_json(prov_path, provenance)
        if explicit_provenance:
            previous_provenance = str(prov_path)

    ns = argparse.Namespace(
        input=str(index_path),
        out=str(out_path),
        meta_out=str(meta_path),
        reports_dir=str(reports_dir),
        previous_provenance=previous_provenance,
        msdata=str(msdata_path),
        freshness_window="1h",
        min_age_coverage=0.95,
        force_full=False,
        now=now,
    )
    if revalidate:
        ns.revalidate = True
    if detail_fetch_state is not None:
        state_path = cache / "detail_fetch_state.json"
        write_json(state_path, {"items": _fetch_state(detail_fetch_state)})
        ns.detail_fetch_state = str(state_path)

    assert sm.cmd_detect_changed(ns) == 0
    return (
        json.loads(out_path.read_text(encoding="utf-8")),
        json.loads(meta_path.read_text(encoding="utf-8")),
    )


def test_parse_index_extracts_updated_age_metadata():
    html = """
    <html><body>
      <div id="menu_hanyou">
        <h4>100</h4>
        <ul>
          <li><a href="//w.atwiki.jp/battle-operation2/pages/343.html" title="ザクⅡ (12h)">ザクⅡ</a></li>
          <li><a href="//w.atwiki.jp/battle-operation2/pages/341.html">ジム</a></li>
        </ul>
      </div>
    </body></html>
    """

    assert parse_index(html) == [
        {
            "name": "ザクⅡ",
            "url": _page_url(343),
            "page_id": 343,
            "cost": 100,
            "属性": "汎用",
            "updated_age_text": "12h",
            "updated_age_seconds": 12 * 3600,
        },
        {
            "name": "ジム",
            "url": _page_url(341),
            "page_id": 341,
            "cost": 100,
            "属性": "汎用",
            "updated_age_text": None,
            "updated_age_seconds": None,
        },
    ]


def test_parse_index_includes_steam_limited_entries():
    html = """
    <html><body>
      <div id="menu_hanyou">
        <h4>700</h4>
        <ul>
          <li><a href="//w.atwiki.jp/battle-operation2/pages/6994.html">ウイングガンダムゼロ【EW】</a></li>
        </ul>
      </div>
      <div id="menu_etc">
        <h3>Steam版限定</h3>
        <ul>
          <li><a href="//w.atwiki.jp/battle-operation2/pages/5529.html" title="フリーダムガンダム (43d)">フリーダムガンダム</a></li>
          <li><a href="//w.atwiki.jp/battle-operation2/pages/6180.html" title="ゴッドガンダム (3d)">ゴッドガンダム</a></li>
          <li><a href="//w.atwiki.jp/battle-operation2/pages/6603.html" title="ウイングガンダムゼロ (59d)">ウイングガンダムゼロ</a></li>
        </ul>
      </div>
    </body></html>
    """

    items = parse_index(html)

    assert [item["name"] for item in items] == [
        "ウイングガンダムゼロ【EW】",
        "フリーダムガンダム",
        "ゴッドガンダム",
        "ウイングガンダムゼロ",
    ]
    assert items[1]["url"] == _page_url(5529)
    assert items[1]["cost"] is None
    assert items[1]["属性"] is None
    assert items[1]["updated_age_text"] == "43d"
    assert items[1]["updated_age_seconds"] == 43 * 86400


def test_parse_iso_datetime_assumes_utc_for_naive_timestamp():
    parsed = parse_iso_datetime("2026-03-05T14:47:11")
    assert parsed.tzinfo is not None
    assert parsed.utcoffset().total_seconds() == 0


def test_select_changed_index_items_ignores_unknown_cost_and_attr():
    selected, meta = _select_changed(
        [_index_item("フリーダムガンダム", 5529, cost=None, attr=None, age_days=43)],
        previous_generated_at="2026-04-11T09:00:00Z",
        previous_msdata_index={"フリーダムガンダム": _msdata_entry(5529, cost=700)},
        now="2026-04-12T09:00:00Z",
    )

    assert selected == []
    assert meta["candidate_count"] == 0
    assert meta["reason_counts"] == {}


@pytest.mark.parametrize(
    ("fetched_at", "expected_names", "expected_reasons"),
    [
        ("2026-04-01T09:00:00Z", ["ギャプランTR-5"], {"stale_detail_cache": 1}),
        ("2026-04-20T09:00:00Z", [], {}),
        (None, ["ギャプランTR-5"], {"stale_detail_cache": 1}),
    ],
    ids=["stale_detail_cache", "fresh_detail_cache", "missing_detail_fetch_history"],
)
def test_select_changed_index_items_detail_cache_staleness(
    fetched_at, expected_names, expected_reasons
):
    detail_state = _fetch_state({5254: fetched_at}) if fetched_at is not None else {}

    selected, meta = _select_changed(
        [_index_item("ギャプランTR-5", 5254, cost=500, age_days=30)],
        previous_generated_at="2026-04-20T09:00:00Z",
        previous_msdata_index={"ギャプランTR-5": _msdata_entry(5254, cost=500)},
        now="2026-04-23T09:00:00Z",
        detail_fetch_state=detail_state,
        stale_detail_seconds=14 * 86400,
    )

    assert [item["name"] for item in selected] == expected_names
    if expected_names:
        assert selected[0]["change_reasons"] == ["stale_detail_cache"]
    assert meta["candidate_count"] == len(expected_names)
    assert meta["reason_counts"] == expected_reasons


@pytest.mark.parametrize(
    ("items", "previous_generated_at", "now", "extra_kwargs"),
    [
        (
            [{"name": "A", "url": _page_url(1)}, {"name": "B", "url": _page_url(2)}],
            "2026-04-20T09:00:00Z",
            "2026-04-23T09:00:00Z",
            {"detail_fetch_state": {}, "stale_detail_seconds": 14 * 86400},
        ),
        (
            [
                {
                    "name": "A",
                    "url": "https://example.test/1",
                    "updated_age_seconds": 86400,
                }
            ],
            None,
            "2026-06-11T09:00:00Z",
            {"revalidate": True, "detail_fetch_state": {}},
        ),
    ],
    ids=["with_stale_enabled", "wins_over_revalidate"],
)
def test_select_changed_index_items_force_full(
    items, previous_generated_at, now, extra_kwargs
):
    selected, meta = _select_changed(
        items,
        previous_generated_at=previous_generated_at,
        now=now,
        force_full=True,
        **extra_kwargs,
    )

    assert selected == items
    assert meta["mode"] == "full"
    assert meta["fast_path"] is False
    assert meta["fallback_reason"] == "force_full"
    assert meta["candidate_count"] == len(items)


def test_cmd_detect_changed_selects_recent_and_mismatched_records(tmp_path: Path):
    selected, meta = _run_cmd_detect_changed(
        tmp_path,
        [
            _index_item("旧機体", 100, cost=300, attr="汎用", age_days=103),
            _index_item("最近更新機", 101, cost=350, attr="汎用", age_days=1),
            _index_item("コスト変更機", 102, cost=500, attr="強襲", age_days=103),
            _index_item("新規機体", 103, cost=550, attr="支援", age_days=103),
        ],
        msdata=[
            _msdata_record("旧機体", 100, cost=300, attr="汎用"),
            _msdata_record("最近更新機", 101, cost=350, attr="汎用"),
            _msdata_record("コスト変更機", 102, cost=450, attr="強襲"),
        ],
        provenance={"generated_at": "2026-03-05T14:47:11Z"},
    )

    assert [item["name"] for item in selected] == [
        "最近更新機",
        "コスト変更機",
        "新規機体",
    ]
    assert meta["fast_path"] is True
    assert meta["fallback_reason"] == ""
    assert meta["candidate_count"] == 3
    assert meta["reason_counts"]["recent_update"] == 1
    assert meta["reason_counts"]["cost_changed"] == 1
    assert meta["reason_counts"]["new_name"] == 1


def test_find_latest_provenance_discovers_nested_year_month_layout(tmp_path: Path):
    nested = tmp_path / "reports" / "2026" / "03"
    nested.mkdir(parents=True)
    write_json(
        nested / "provenance_20260305.json", {"generated_at": "2026-03-05T14:47:11Z"}
    )

    path, data = find_latest_provenance(tmp_path / "reports")

    assert path == nested / "provenance_20260305.json"
    assert data == {"generated_at": "2026-03-05T14:47:11Z"}


@pytest.mark.parametrize(
    ("items", "provenance", "explicit_provenance"),
    [
        (
            [
                _index_item("旧機体", 100, cost=300, age_days=103),
                _index_item("最近更新機", 101, cost=350, age_days=1),
            ],
            None,
            False,
        ),
        ([_index_item("A", 100, cost=300, age_days=1)], "{invalid", True),
        (
            [_index_item("A", 100, cost=300, age_days=1)],
            {"generated_at": "bad timestamp"},
            True,
        ),
    ],
    ids=["missing_provenance", "invalid_json", "invalid_generated_at"],
)
def test_cmd_detect_changed_falls_back_on_invalid_provenance(
    tmp_path: Path, items, provenance, explicit_provenance
):
    selected, meta = _run_cmd_detect_changed(
        tmp_path,
        items,
        provenance=provenance,
        explicit_provenance=explicit_provenance,
    )

    assert len(selected) == len(items)
    assert meta["fast_path"] is False
    assert meta["fallback_reason"] == "missing_previous_provenance"


def test_select_changed_index_items_revalidate_selects_updated_since_fetch():
    items = [
        # 前回取得（5日前）より後に更新（2日前）→ 再取得対象
        _index_item("更新済み機", 1, age_days=2),
        # 前回取得（5日前）より前の更新（30日前）→ スキップ
        _index_item("未更新機", 2, age_days=30),
        # 取得履歴なし（前回失敗 or 新規）→ 再取得対象
        _index_item("取得履歴なし機", 3, age_days=30),
    ]
    msdata_index = {
        name: _msdata_entry(i)
        for i, name in enumerate(["更新済み機", "未更新機", "取得履歴なし機"], start=1)
    }

    selected, meta = _select_changed(
        items,
        previous_generated_at=None,  # 前回プロビナンスに依存しない
        previous_msdata_index=msdata_index,
        now="2026-06-11T09:00:00Z",
        revalidate=True,
        detail_fetch_state=_fetch_state(
            {1: "2026-06-06T09:00:00Z", 2: "2026-06-06T09:00:00Z"}
        ),
    )

    assert [item["name"] for item in selected] == ["更新済み機", "取得履歴なし機"]
    assert selected[0]["change_reasons"] == ["updated_since_fetch"]
    assert selected[1]["change_reasons"] == ["missing_fetch_history"]
    assert meta["mode"] == "revalidate"
    assert meta["fast_path"] is False
    assert meta["fallback_reason"] == "revalidate"
    assert meta["candidate_count"] == 2
    assert meta["reason_counts"] == {
        "updated_since_fetch": 1,
        "missing_fetch_history": 1,
    }


@pytest.mark.parametrize(
    ("include_url", "previous_generated_at", "now", "min_age_coverage", "extra_kwargs"),
    [
        (
            True,
            None,
            "2026-06-11T09:00:00Z",
            0.9,
            {"revalidate": True, "detail_fetch_state": {}},
        ),
        (False, "2026-03-05T14:47:11Z", "2026-03-07T14:47:11Z", 0.95, {}),
    ],
    ids=["revalidate", "fast"],
)
def test_select_changed_index_items_falls_back_on_low_age_coverage(
    include_url, previous_generated_at, now, min_age_coverage, extra_kwargs
):
    items = [
        {
            "name": name,
            **({"url": f"https://example.test/{i}"} if include_url else {}),
            "updated_age_seconds": None,
        }
        for i, name in enumerate(("A", "B"), start=1)
    ]

    selected, meta = _select_changed(
        items,
        previous_generated_at=previous_generated_at,
        now=now,
        min_age_coverage=min_age_coverage,
        **extra_kwargs,
    )

    assert selected == items
    assert meta["fast_path"] is False
    assert meta["fallback_reason"] == "low_age_coverage"
    assert meta["candidate_count"] == 2
    # 通知メールが同じしきい値で警告できるよう、判定に使った値を残す。
    assert meta["min_age_coverage"] == min_age_coverage


@pytest.mark.parametrize(
    ("item", "prev_cost", "fetch_state", "stale_seconds", "expected_reason"),
    [
        (
            _index_item("コスト変更機", 1, cost=500, age_days=30),
            450,
            _fetch_state({1: "2026-06-10T09:00:00Z"}),
            None,
            "cost_changed",
        ),
        (
            _index_item("取得履歴なし機", 1, age_days=30),
            300,
            {},
            40 * 86400,  # 本番同様 stale 判定が有効でも二重計上しない
            "missing_fetch_history",
        ),
    ],
    ids=["keeps_identity_checks", "does_not_double_count_missing_history"],
)
def test_select_changed_index_items_revalidate_single_reason(
    item, prev_cost, fetch_state, stale_seconds, expected_reason
):
    selected, meta = _select_changed(
        [item],
        previous_generated_at=None,
        previous_msdata_index={item["name"]: _msdata_entry(1, cost=prev_cost)},
        now="2026-06-11T09:00:00Z",
        revalidate=True,
        detail_fetch_state=fetch_state,
        stale_detail_seconds=stale_seconds,
    )

    assert [s["name"] for s in selected] == [item["name"]]
    assert selected[0]["change_reasons"] == [expected_reason]
    assert meta["reason_counts"] == {expected_reason: 1}


def test_cmd_detect_changed_revalidate_mode(tmp_path: Path):
    selected, meta = _run_cmd_detect_changed(
        tmp_path,
        [
            _index_item("更新済み機", 1, age_days=1),
            _index_item("未更新機", 2, age_days=60),
        ],
        msdata=[_msdata_record("更新済み機", 1), _msdata_record("未更新機", 2)],
        detail_fetch_state={1: "2026-06-01T09:00:00Z", 2: "2026-06-01T09:00:00Z"},
        now="2026-06-11T09:00:00Z",
        revalidate=True,
    )

    assert [item["name"] for item in selected] == ["更新済み機"]
    assert meta["mode"] == "revalidate"
    assert meta["fallback_reason"] == "revalidate"
    assert meta["candidate_count"] == 1
