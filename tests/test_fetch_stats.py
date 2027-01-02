"""ネットワーク取得統計（fetch stats）とレート制限の挙動を検証する。"""

from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

import ms_data.net.cache_http as cache_http
import ms_data.scraping.scrape_msdata as sm
from ms_data.net.cache_http import CacheConfig, CacheHTTP
from ms_data.scraping.fetch_state import write_fetch_stats
from ms_data.scraping.semantic_hash import semantic_sha256

from helpers import make_details_args, make_mock_http_client, read_json, write_json

HTML = (
    "<html><title>T</title><table><tr><th></th><th>LV1</th></tr>"
    "<tr><th>機体HP</th><td>10000</td></tr></table></html>"
)
_STARTED = datetime(2026, 6, 11, 9, 0, tzinfo=timezone.utc)


def _ok_html(_req: httpx.Request) -> httpx.Response:
    return httpx.Response(status_code=200, text=HTML)


def _make_cache(
    tmp_path: Path,
    handler=_ok_html,
    *,
    ttl_seconds: int = 0,
    min_interval_seconds: float = 0.0,
    semantic_hash=semantic_sha256,
) -> CacheHTTP:
    cfg = CacheConfig(
        root=tmp_path,
        ttl_seconds=ttl_seconds,
        min_interval_seconds=min_interval_seconds,
    )
    return CacheHTTP(make_mock_http_client(handler), cfg, semantic_hash=semantic_hash)


def _record_stats(
    path: Path,
    phase: str,
    stats: dict[str, int],
    duration: float,
    *,
    reset: bool = False,
) -> None:
    write_fetch_stats(
        path,
        phase,
        stats,
        started_at=_STARTED,
        duration_seconds=duration,
        reset=reset,
    )


def test_stats_counts_200_and_cache_hit(tmp_path: Path):
    cache = _make_cache(tmp_path, ttl_seconds=3600)
    cache.get("https://example.test/page")
    assert cache.stats["network_requests"] == 1
    assert cache.stats["status_200"] == 1
    assert cache.stats["body_bytes"] == len(HTML.encode("utf-8"))
    assert cache.stats["cache_hits"] == 0

    # TTL内の2回目はキャッシュヒット（ネットワークに行かない）
    cache.get("https://example.test/page")
    assert cache.stats["network_requests"] == 1
    assert cache.stats["cache_hits"] == 1


def test_stats_counts_304(tmp_path: Path):
    responses = iter(
        [
            httpx.Response(status_code=200, headers={"ETag": "A"}, text=HTML),
            httpx.Response(status_code=304),
        ]
    )
    cache = _make_cache(tmp_path, lambda _req: next(responses))
    cache.get("https://example.test/page")
    cache.get("https://example.test/page")
    assert cache.stats["network_requests"] == 2
    assert cache.stats["status_200"] == 1
    assert cache.stats["status_304"] == 1
    # 304 では body を受信しない
    assert cache.stats["body_bytes"] == len(HTML.encode("utf-8"))


@pytest.mark.parametrize(
    ("status_code", "text", "expected_exc"),
    [(500, "error", httpx.HTTPStatusError), (304, "", RuntimeError)],
    ids=[
        "http_500_raises_status_error",
        "http_304_without_cache_raises_runtime_error",
    ],
)
def test_stats_counts_error_responses(tmp_path: Path, status_code, text, expected_exc):
    cache = _make_cache(
        tmp_path, lambda _req: httpx.Response(status_code=status_code, text=text)
    )
    with pytest.raises(expected_exc):
        cache.get("https://example.test/page")
    assert cache.stats["failures"] == 1
    assert cache.stats["status_200"] == 0
    assert cache.stats["status_304"] == 0


def test_rate_limit_waits_only_for_network_requests(monkeypatch, tmp_path: Path):
    sleeps: list[float] = []
    monkeypatch.setattr(cache_http.time, "sleep", lambda s: sleeps.append(s))
    cache = _make_cache(tmp_path, ttl_seconds=3600, min_interval_seconds=0.5)

    cache.get("https://example.test/a")
    assert sleeps == []  # 初回リクエストは待機しない

    cache.get("https://example.test/b")
    assert len(sleeps) == 1  # 2回目のネットワーク取得は間隔を保つ

    cache.get("https://example.test/a")  # キャッシュヒット
    assert len(sleeps) == 1  # キャッシュヒットでは待機しない


def test_cache_hit_skips_semantic_recompute(tmp_path: Path):
    calls = {"n": 0}

    def counting(html: str) -> str:
        calls["n"] += 1
        return semantic_sha256(html)

    cache = _make_cache(tmp_path, ttl_seconds=3600, semantic_hash=counting)
    _text, meta1 = cache.get("https://example.test/page")
    assert calls["n"] == 1

    _text2, meta2 = cache.get("https://example.test/page")
    assert calls["n"] == 1  # 内容が同一ならセマンティック再計算しない
    assert meta2["semantic_sha256"] == meta1["semantic_sha256"]
    assert meta2["semantic_changed"] is False


def test_write_fetch_stats_merges_phases_and_totals(tmp_path: Path):
    path = tmp_path / "fetch_stats.json"
    _record_stats(
        path, "index", {"network_requests": 1, "status_200": 1, "body_bytes": 100}, 1.5
    )
    _record_stats(
        path,
        "details",
        {"network_requests": 10, "status_200": 9, "body_bytes": 900},
        20.0,
    )

    data = read_json(path)
    assert set(data["phases"]) == {"index", "details"}
    assert data["totals"]["network_requests"] == 11
    assert data["totals"]["status_200"] == 10
    assert data["totals"]["body_bytes"] == 1000
    assert data["totals"]["duration_seconds"] == pytest.approx(21.5)
    assert data["generated_at"]


def test_cmd_details_writes_fetch_stats(monkeypatch, tmp_path: Path):
    url = "https://example.test/ms/1"
    idx_path = tmp_path / "index.json"
    write_json(idx_path, [{"name": "Dummy", "url": url, "cost": 300, "属性": "汎用"}])
    monkeypatch.setattr(
        sm, "get_client", lambda *a, **k: make_mock_http_client(_ok_html)
    )
    monkeypatch.setattr(sm, "parse_details", lambda _text: {1: {"MS名": "Dummy_LV1"}})
    monkeypatch.chdir(tmp_path)

    stats_path = tmp_path / "cache/fetch_stats.json"
    args = make_details_args(
        idx_path,
        tmp_path / "details.jsonl",
        detail_fetch_state_out=tmp_path / "detail_fetch_state.json",
        fetch_stats_out=stats_path,
    )
    assert sm.cmd_details(args) == 0
    data = read_json(stats_path)
    assert data["phases"]["details"]["network_requests"] == 1
    assert data["phases"]["details"]["status_200"] == 1
    assert data["phases"]["details"]["body_bytes"] == len(HTML.encode("utf-8"))
    assert data["phases"]["details"]["duration_seconds"] >= 0


def test_write_fetch_stats_reset_discards_previous_run(tmp_path: Path):
    path = tmp_path / "fetch_stats.json"
    # 前回実行: index + details
    _record_stats(
        path, "index", {"network_requests": 1, "body_bytes": 100}, 1.0, reset=True
    )
    _record_stats(
        path, "details", {"network_requests": 600, "body_bytes": 999999}, 300.0
    )
    # 今回実行: index のみ（details が走らないケース）。reset で前回分を破棄
    _record_stats(
        path, "index", {"network_requests": 1, "body_bytes": 200}, 2.0, reset=True
    )

    data = read_json(path)
    assert set(data["phases"]) == {"index"}  # 前回の details が混入しない
    assert data["totals"]["network_requests"] == 1
    assert data["totals"]["body_bytes"] == 200


@pytest.mark.parametrize("broken", [None, 1, "x", [1]])
def test_write_fetch_stats_drops_non_dict_phase_entries(tmp_path: Path, broken):
    # 壊れた既存ファイル（フェーズ値が dict でない）でも落ちずに記録を続ける。
    path = tmp_path / "fetch_stats.json"
    write_json(path, {"phases": {"index": broken, "labels": {"network_requests": 2}}})

    _record_stats(path, "details", {"network_requests": 10}, 3.0)

    data = read_json(path)
    assert set(data["phases"]) == {"labels", "details"}
    assert data["totals"]["network_requests"] == 12
    assert data["totals"]["duration_seconds"] == pytest.approx(3.0)
