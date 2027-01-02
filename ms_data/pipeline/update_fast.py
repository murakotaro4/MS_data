"""差分のみ取得して取り込む `update-fast` 業務フローと関連ステップの制御。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from ms_data.core import paths, task_runner
from ms_data.core.env import env_flag, env_float, env_int, env_str
from ms_data.core.json_io import convert_jsonl_to_json, load_json
from ms_data.core.task_runner import env, network_flags, optional_arg, switch
from ms_data.scraping.change_detection import can_use_changed_only
from ms_data.scraping.defaults import DEFAULT_RATE, INDEX_URL

SCRAPE_MODULE = "ms_data.scraping.scrape_msdata"


def changed_index_out() -> str:
    return env("CHANGED_INDEX_OUT", paths.CHANGED_INDEX_JSON)


def changed_meta_out() -> str:
    return env("CHANGED_META_OUT", paths.CHANGED_INDEX_META_JSON)


def detail_fetch_state() -> str:
    return env("DETAIL_FETCH_STATE", paths.DETAIL_FETCH_STATE_JSON)


def _fast_ttl() -> str:
    return env("FAST_TTL", env("TTL", "1h"))


def run_scrape(*args: str) -> int:
    return task_runner.run_python_module(SCRAPE_MODULE, *args)


def index_argv(ttl: str) -> list[str]:
    """`index` サブコマンドの引数（scrape-index / update-fast 共用）。"""
    return [
        "index",
        "--url",
        env("INDEX_URL", INDEX_URL),
        "--out",
        env("INDEX_OUT", paths.INDEX_JSON),
        "--ttl",
        ttl,
        *network_flags(),
    ]


def fetch_rate_limit_ttl(ttl: str) -> list[str]:
    """詳細取得系サブコマンド共通の `--rate/--limit/--ttl`。"""
    return [
        "--rate",
        str(env_float("RATE", DEFAULT_RATE)),
        "--limit",
        str(env_int("LIMIT", 0)),
        "--ttl",
        ttl,
    ]


def details_argv(
    *,
    input_path: str,
    ttl: str,
    changed_only: bool,
) -> list[str]:
    """`details` サブコマンドの引数。"""
    args = [
        "details",
        "--in",
        input_path,
        "--out",
        env("DETAILS_OUT", paths.DETAILS_JSONL),
        *fetch_rate_limit_ttl(ttl),
        "--detail-fetch-state-out",
        detail_fetch_state(),
        "--overrides-dir",
        env("OFFICIAL_OVERRIDES_DIR", paths.OFFICIAL_OVERRIDES_DIR),
        *network_flags(),
    ]
    if changed_only:
        args.append("--changed-only")
    return args


def detect_changed_argv() -> list[str]:
    """`detect-changed` サブコマンドの引数。"""
    return [
        "detect-changed",
        "--in",
        env("INDEX_OUT", paths.INDEX_JSON),
        "--out",
        changed_index_out(),
        "--meta-out",
        changed_meta_out(),
        "--reports-dir",
        env("REPORTS_DIR", paths.REPORTS_DIR),
        "--msdata",
        env("MSDATA", paths.MSDATA),
        "--freshness-window",
        env("FRESHNESS_WINDOW", "1h"),
        "--detail-fetch-state",
        detail_fetch_state(),
        "--overrides-dir",
        env("OFFICIAL_OVERRIDES_DIR", paths.OFFICIAL_OVERRIDES_DIR),
        "--stale-detail-days",
        env("STALE_DETAIL_DAYS", "14"),
        "--min-age-coverage",
        str(env_float("MIN_AGE_COVERAGE", 0.95)),
        *optional_arg("--previous-provenance", "PREVIOUS_PROVENANCE"),
        *optional_arg("--now", "NOW"),
        *switch("--force-full", "FORCE_FULL"),
        *switch("--revalidate", "REVALIDATE"),
    ]


def run_detect_changed() -> int:
    return run_scrape(*detect_changed_argv())


def import_details() -> int:
    """details.jsonl → details.json 変換 → msData.json へマージ。"""
    details_jsonl = env("DETAILS_OUT", paths.DETAILS_JSONL)
    details_json = env("DETAILS_JSON", paths.DETAILS_JSON)
    rc = convert_jsonl_to_json(details_jsonl, details_json)
    if rc != 0:
        return rc
    return task_runner.run_python_module(
        "ms_data.pipeline.update_msdata", "-i", details_json
    )


def validate_strict() -> int:
    return task_runner.run_python_module(
        "ms_data.validation.validate_msdata",
        env("MSDATA", paths.MSDATA),
        "--fail-on-typo",
    )


def _load_detect_changed_outputs() -> (
    tuple[list[dict[str, Any]], dict[str, Any]] | None
):
    """detect-changed の出力 2 ファイルを読み、形が不正なら None（エラー出力済み）。"""
    try:
        changed_index = load_json(Path(changed_index_out()))
        meta = load_json(Path(changed_meta_out()))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: failed to read detect-changed outputs: {exc}", file=sys.stderr)
        return None

    if not isinstance(changed_index, list) or not isinstance(meta, dict):
        print(
            "ERROR: invalid detect-changed output shape "
            f"(index={type(changed_index).__name__}, meta={type(meta).__name__})",
            file=sys.stderr,
        )
        return None
    return changed_index, meta


def _fetch_changed_details(
    changed_index: list[dict[str, Any]], meta: dict[str, Any], ttl: str
) -> int:
    """候補ページの詳細を取得する。理由が recent_update のみなら --changed-only。"""
    use_changed_only = can_use_changed_only(changed_index, meta) and not env_flag(
        "NO_NET"
    )
    return run_scrape(
        *details_argv(
            input_path=changed_index_out(),
            ttl="0s" if use_changed_only else ttl,
            changed_only=use_changed_only,
        )
    )


def _import_and_validate_if_details() -> int:
    """details 出力が空でなければ import-details → validate-strict。"""
    details_jsonl = Path(env("DETAILS_OUT", paths.DETAILS_JSONL))
    if not details_jsonl.exists() or details_jsonl.stat().st_size == 0:
        print("update-fast: details output is empty, skip import/validate")
        return 0

    rc = import_details()
    if rc != 0:
        return rc
    return validate_strict()


def run_update_fast() -> int:
    """差分のみ取得する高速更新（毎日の自動更新が使う一気通貫フロー）。

    流れ:
    1. index 取得（FAST_TTL、既定 1h）
    2. detect-changed で再取得候補を選定 → 候補ゼロなら終了
    3. 候補理由がすべて recent_update なら --changed-only + TTL 0s で
       詳細取得（セマンティック変化のないページはパースをスキップ）。
       それ以外の理由が混ざる場合は通常取得
    4. 取得結果があれば import-details → validate-strict
    """
    ttl = _fast_ttl()
    raw_out = env_str("OFFICIAL_OVERRIDE_RAW_OUT")
    if raw_out:
        raw_path = Path(raw_out)
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        raw_path.write_text("[]\n", encoding="utf-8")
    audit_out = env_str("SOURCE_SLOT_AUDIT_OUT")
    if audit_out:
        from ms_data.audit.source_slots import empty_audit

        audit_path = Path(audit_out)
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        audit_path.write_text(json.dumps(empty_audit()) + "\n", encoding="utf-8")

    rc = run_scrape(*index_argv(ttl))
    if rc != 0:
        return rc

    rc = run_detect_changed()
    if rc != 0:
        return rc

    outputs = _load_detect_changed_outputs()
    if outputs is None:
        return 1
    changed_index, meta = outputs

    # 候補ゼロ・全件取得失敗でも今回の空結果を保存し、前回の取得証拠を残さない。
    for path, empty in (
        (Path(env("DETAILS_OUT", paths.DETAILS_JSONL)), ""),
        (Path(env("DETAILS_JSON", paths.DETAILS_JSON)), "[]\n"),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(empty, encoding="utf-8")

    if int(meta.get("candidate_count", 0)) <= 0:
        print("update-fast: no candidate pages, skip details/import/validate")
        return 0

    rc = _fetch_changed_details(changed_index, meta, ttl)
    if rc != 0:
        return rc

    return _import_and_validate_if_details()
