"""テスト共通ヘルパー（MS レコード factory / JSON 書き出し）。

pytest が tests/ を sys.path に載せるため `from helpers import ...` で参照する。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

# schema の required を満たす最小レコード（旋回は地上側で満たす）
_MINIMAL_RECORD: dict[str, Any] = {
    "MS名": "テスト機_LV1",
    "属性": "汎用",
    "コスト": 300,
    "HP": 12000,
    "スピード": 125,
    "スラスター": 65,
    "高速移動": 190,
    "射撃補正": 20,
    "格闘補正": 15,
    "耐ビーム補正": 12,
    "耐実弾補正": 10,
    "耐格闘補正": 8,
    "近スロット": 10,
    "中スロット": 8,
    "遠スロット": 6,
}

# 一般的な地上機を模した任意項目（wiki_url / 旋回 / 出撃可否）
_FULL_EXTRAS: dict[str, Any] = {
    "wiki_url": "https://example.com/ms/test",
    "旋回_地上_通常時": 75,
    "出撃_地上可": True,
    "出撃_宇宙可": True,
}


def make_ms_record(ms_name: str = "テスト機_LV1", **overrides: Any) -> dict[str, Any]:
    """必須項目 + 代表的な任意項目を持つ MS レコードを返す。"""
    record = {**_MINIMAL_RECORD, **_FULL_EXTRAS, "MS名": ms_name}
    record.update(overrides)
    return record


def make_minimal_ms_record(**overrides: Any) -> dict[str, Any]:
    """schema の required だけを満たす MS レコードを返す（旋回・出撃可否なし）。"""
    record = dict(_MINIMAL_RECORD)
    record.update(overrides)
    return record


def write_json(path: Path, data: object, *, indent: int | None = 2) -> None:
    """親ディレクトリを作ってから UTF-8 / ensure_ascii=False で JSON を書く。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=indent), encoding="utf-8"
    )


def read_json(path: Path) -> Any:
    """UTF-8 の JSON ファイルを読み込む。"""
    return json.loads(path.read_text(encoding="utf-8"))


def write_override_file(
    directory: Path,
    overrides: list[dict[str, Any]],
    *,
    filename: str = "20260528.json",
    **meta: Any,
) -> Path:
    """official_overrides の JSON ファイルを書き出してそのパスを返す。"""
    path = directory / filename
    write_json(path, {"schema_version": "1", **meta, "overrides": overrides})
    return path


def make_details_args(
    input_path: Path | str,
    out_path: Path | str,
    *,
    detail_fetch_state_out: Path | str,
    **overrides: Any,
) -> SimpleNamespace:
    """scrape_msdata.cmd_details 用の引数オブジェクトを作る。"""
    return SimpleNamespace(
        **{
            "input": input_path,
            "out": out_path,
            "rate": 100.0,
            "limit": 0,
            "ttl": "0s",
            "no_network": False,
            "force": False,
            "changed_only": False,
            "detail_fetch_state_out": detail_fetch_state_out,
            **overrides,
        }
    )


def make_mock_http_client(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    follow_redirects: bool = True,
) -> httpx.Client:
    """MockTransport 付きの httpx.Client を作る。"""
    return httpx.Client(
        transport=httpx.MockTransport(handler), follow_redirects=follow_redirects
    )


def make_fetch_state(
    url: str,
    override_values: dict[str, dict[str, Any]],
    *,
    run_at: str,
    fetched_at: str | None = None,
    **item_overrides: Any,
) -> dict[str, Any]:
    """正常取得・解析済みの detail_fetch_state dict を作る。"""
    item: dict[str, Any] = {
        "attempted_at": run_at,
        "fetched_at": fetched_at or run_at,
        "http_status": 200,
        "ok": True,
        "network_fetched": True,
        "parse_status": "parsed",
        "override_values": override_values,
        **item_overrides,
    }
    return {"run_started_at": run_at, "items": {url: item}}
