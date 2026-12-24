#!/usr/bin/env python3
"""タスクランナー: `uv run python -m ms_data.tasks <target>` の実装。

各 task_* 関数が1ターゲットに対応し、環境変数で入出力パスや動作を
上書きできる（例: `MSDATA=path/to.json uv run python -m ms_data.tasks validate`）。
ターゲット一覧は TASKS（または `tasks help`）を参照。
実処理は各モジュールにあり、ここでは環境変数を CLI 引数へ写して
サブプロセスとして起動するだけ（判定・アーカイブ等のロジックは持たない）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from ms_data.core import paths
from ms_data.core.dates import today_jst
from ms_data.core.env import env_flag as _env_flag
from ms_data.core.env import env_float as _env_float
from ms_data.core.env import env_int as _env_int
from ms_data.core.env import env_str as _env_str
from ms_data.core.json_io import load_json as _load_json_file
from ms_data.pipeline.restore_snapshot import create_snapshot
from ms_data.scraping.change_detection import (
    can_use_changed_only as _can_use_changed_only,
)
from ms_data.scraping.defaults import DEFAULT_RATE, DEFAULT_TTL, INDEX_URL

# 既定パス・既定値（対応する環境変数で上書き可能）
DEFAULT_MSDATA = paths.MSDATA.as_posix()  # MSDATA
DEFAULT_INDEX_OUT = paths.INDEX_JSON.as_posix()  # INDEX_OUT
DEFAULT_DETAILS_OUT = paths.DETAILS_JSONL.as_posix()  # DETAILS_OUT
DEFAULT_DETAILS_JSON = paths.DETAILS_JSON.as_posix()  # DETAILS_JSON
DEFAULT_HTML_DIR = paths.HTML_CACHE_DIR.as_posix()  # HTML_DIR
DEFAULT_REPORTS_DIR = paths.REPORTS_DIR.as_posix()  # REPORTS_DIR
DEFAULT_LABELS_OUT = paths.LABELS_RAW_JSONL.as_posix()  # LABELS_OUT
DEFAULT_OVERRIDES_DIR = (
    paths.OFFICIAL_OVERRIDES_DIR.as_posix()
)  # OFFICIAL_OVERRIDES_DIR
DEFAULT_OFFICIAL_OVERRIDES_SCHEMA = paths.OFFICIAL_OVERRIDES_SCHEMA.as_posix()
DEFAULT_REPORTS_MANIFEST = paths.REPORTS_MANIFEST.as_posix()
DEFAULT_REPORT_SCHEMA_DIR = paths.REPORT_SCHEMAS_DIR.as_posix()
DEFAULT_CHANGED_INDEX_OUT = paths.CHANGED_INDEX_JSON.as_posix()
DEFAULT_CHANGED_META_OUT = paths.CHANGED_INDEX_META_JSON.as_posix()
DEFAULT_DETAIL_FETCH_STATE = paths.DETAIL_FETCH_STATE_JSON.as_posix()
DEFAULT_FIELD_COMPLETENESS_ALLOWLIST = paths.FIELD_COMPLETENESS_ALLOWLIST.as_posix()
DEFAULT_WEAPONS = paths.WEAPONS_JSON.as_posix()  # WEAPONS
DEFAULT_WEAPONS_SCHEMA = paths.WEAPONS_SCHEMA.as_posix()  # WEAPONS_SCHEMA


# ---------------------------------------------------------------------------
# 共通ヘルパー
# ---------------------------------------------------------------------------


def _env(name: str, default: str) -> str:
    """default 付き env_str の str 確定版（戻り値が None にならない）。"""
    return _env_str(name, default) or default


def _today() -> str:
    return today_jst()


def _run(*args: str) -> int:
    completed = subprocess.run(args, check=False)
    return int(completed.returncode)


def _run_python_module(module: str, *args: str) -> int:
    return _run(sys.executable, "-m", module, *args)


def _require_env(name: str) -> str:
    """必須の環境変数を取得する（未設定なら即終了）。"""
    value = _env_str(name)
    if value is None:
        raise SystemExit(f"ERROR: environment variable {name} is required")
    return value


def _optional_arg(flag: str, env_name: str) -> list[str]:
    """環境変数が設定されていれば `[flag, 値]`、未設定・空なら空リスト。"""
    value = _env_str(env_name)
    return [flag, value] if value else []


def _switch(flag: str, env_name: str) -> list[str]:
    """真偽の環境変数が立っていれば `[flag]`、そうでなければ空リスト。"""
    return [flag] if _env_flag(env_name) else []


def _network_flags() -> list[str]:
    """NO_NET / FORCE 環境変数をスクレイパー共通の CLI フラグに変換する。"""
    return [*_switch("--no-network", "NO_NET"), *_switch("--force", "FORCE")]


def _report_date() -> str:
    return _env("REPORT_DATE", _today())


def _report_out(env_name: str, prefix: str, ext: str) -> str:
    report_date = _report_date()
    reports_dir = _env("REPORTS_DIR", DEFAULT_REPORTS_DIR)
    return _env(
        env_name,
        f"{paths.reports_month_dir(report_date, base_dir=reports_dir)}/{prefix}_{report_date}.{ext}",
    )


def _provenance_out() -> str:
    return _report_out("PROVENANCE_OUT", "provenance", "json")


def _diff_out() -> str:
    return _report_out("DIFF_OUT", "diff_msdata", "md")


def _overrides_audit_out() -> str:
    return _report_out("OFFICIAL_OVERRIDES_AUDIT_OUT", "official_overrides_audit", "md")


def _raw_snapshot_file() -> str:
    return _env("RAW_SNAPSHOT_FILE", f"raw_snapshot_{_report_date()}_runlocal.tar.xz")


def _changed_index_out() -> str:
    return _env("CHANGED_INDEX_OUT", DEFAULT_CHANGED_INDEX_OUT)


def _changed_meta_out() -> str:
    return _env("CHANGED_META_OUT", DEFAULT_CHANGED_META_OUT)


def _detail_fetch_state() -> str:
    return _env("DETAIL_FETCH_STATE", DEFAULT_DETAIL_FETCH_STATE)


def _fast_ttl() -> str:
    return _env("FAST_TTL", _env("TTL", "1h"))


# ---------------------------------------------------------------------------
# 開発ツール・品質チェック
# ---------------------------------------------------------------------------


def task_help() -> int:
    for name in sorted(TASKS):
        print(name)
    return 0


def task_setup() -> int:
    rc = _run("uv", "venv")
    if rc != 0:
        return rc
    return _run("uv", "sync", "--dev")


def task_format() -> int:
    return _run_python_module("black", ".")


def task_format_check() -> int:
    rc = _run_python_module("black", "--check", ".")
    if rc != 0:
        print(
            "ERROR: black フォーマット差分があります。"
            "`uv run python -m ms_data.tasks format`（または `uv run black .`）"
            "を実行してください。",
            file=sys.stderr,
        )
    return rc


def task_lint() -> int:
    return _run_python_module("ruff", "check", ".")


def task_test() -> int:
    return _run_python_module("pytest", "-q")


def task_test_cov() -> int:
    # 計測対象・レポート形式は pyproject.toml の [tool.coverage.*] に一元管理
    return _run_python_module("pytest", "-q", "--cov")


# `ci` が順に実行するターゲット（失敗した時点で停止）
CI_TARGETS: tuple[str, ...] = (
    "validate-report-contract",
    "validate-generated-reports",
    "validate-official-overrides-schema",
    "validate-weapons",
    "verify-snapshot-restore",
    "validate-custom-parts",
    "format-check",
    "lint",
    "test-cov",
    "validate-strict",
)


def task_ci() -> int:
    """品質チェック一括（lint / カバレッジ付きテスト / 各種検証）。"""
    for task_name in CI_TARGETS:
        rc = TASKS[task_name]()
        if rc != 0:
            return rc
    return 0


# ---------------------------------------------------------------------------
# バリデーション
# ---------------------------------------------------------------------------


def task_validate() -> int:
    return _run_python_module(
        "ms_data.validation.validate_msdata", _env("MSDATA", DEFAULT_MSDATA)
    )


def task_validate_strict() -> int:
    return _run_python_module(
        "ms_data.validation.validate_msdata",
        _env("MSDATA", DEFAULT_MSDATA),
        "--fail-on-typo",
    )


def task_validate_official_overrides_schema() -> int:
    return _run_python_module(
        "ms_data.validation.validate_official_overrides_schema",
        "--overrides-dir",
        _env("OFFICIAL_OVERRIDES_DIR", DEFAULT_OVERRIDES_DIR),
        "--schema",
        _env("OFFICIAL_OVERRIDES_SCHEMA", DEFAULT_OFFICIAL_OVERRIDES_SCHEMA),
    )


def task_validate_custom_parts() -> int:
    return _run_python_module(
        "ms_data.validation.validate_custom_parts",
        _env("CUSTOM_PARTS", paths.CUSTOM_PARTS.as_posix()),
    )


def task_validate_weapons() -> int:
    """data/weapons.json（兵装名の一覧）のスキーマ・意味検証。"""
    return _run_python_module(
        "ms_data.validation.validate_weapons",
        _env("WEAPONS", DEFAULT_WEAPONS),
        "--schema",
        _env("WEAPONS_SCHEMA", DEFAULT_WEAPONS_SCHEMA),
    )


def task_update_weapons() -> int:
    """取得済みの機体ページ HTML から data/weapons.json を更新する（追加取得なし）。"""
    return _run_python_module(
        "ms_data.pipeline.update_weapons",
        "--index",
        _env("INDEX_OUT", DEFAULT_INDEX_OUT),
        "--html-dir",
        _env("HTML_DIR", DEFAULT_HTML_DIR),
        "--weapons",
        _env("WEAPONS", DEFAULT_WEAPONS),
    )


def task_validate_report_contract() -> int:
    return _run_python_module(
        "ms_data.validation.validate_report_contract",
        "--mode",
        _env("MODE", "ci"),
        "--manifest",
        _env("REPORTS_MANIFEST", DEFAULT_REPORTS_MANIFEST),
        "--reports-dir",
        _env("REPORTS_DIR", DEFAULT_REPORTS_DIR),
        "--report-date",
        _env("REPORT_DATE", ""),
        "--source-run-id",
        _env("SOURCE_RUN_ID", ""),
        "--head-ref",
        _env("HEAD_REF", ""),
        "--diff-path",
        _env("DIFF_PATH", ""),
        "--provenance-path",
        _env("PROVENANCE_PATH", ""),
        "--artifact-name",
        _env("ARTIFACT_NAME", ""),
        "--snapshot-file",
        _env("SNAPSHOT_FILE", ""),
        "--release-tag",
        _env("RELEASE_TAG", ""),
    )


def task_validate_generated_reports() -> int:
    return _run_python_module(
        "ms_data.validation.validate_generated_reports",
        "--reports-dir",
        _env("REPORTS_DIR", DEFAULT_REPORTS_DIR),
        "--schema-dir",
        _env("REPORT_SCHEMA_DIR", DEFAULT_REPORT_SCHEMA_DIR),
    )


# ---------------------------------------------------------------------------
# スクレイピング・差分検出
# ---------------------------------------------------------------------------


SCRAPE_MODULE = "ms_data.scraping.scrape_msdata"


def _scrape(*args: str) -> int:
    return _run_python_module(SCRAPE_MODULE, *args)


def _index_argv(ttl: str) -> list[str]:
    """`index` サブコマンドの引数（scrape-index / update-fast 共用）。"""
    return [
        "index",
        "--url",
        _env("INDEX_URL", INDEX_URL),
        "--out",
        _env("INDEX_OUT", DEFAULT_INDEX_OUT),
        "--ttl",
        ttl,
        *_network_flags(),
    ]


def _fetch_rate_limit_ttl(ttl: str) -> list[str]:
    """詳細取得系サブコマンド共通の `--rate/--limit/--ttl`。"""
    return [
        "--rate",
        str(_env_float("RATE", DEFAULT_RATE)),
        "--limit",
        str(_env_int("LIMIT", 0)),
        "--ttl",
        ttl,
    ]


def _details_argv(
    *,
    input_path: str | None,
    ttl: str,
    changed_only: bool,
) -> list[str]:
    """`details`（input_path あり）/ `all`（None）サブコマンドの引数。"""
    args = ["details", "--in", input_path] if input_path is not None else ["all"]
    args.extend(
        [
            "--out",
            _env("DETAILS_OUT", DEFAULT_DETAILS_OUT),
            *_fetch_rate_limit_ttl(ttl),
            "--detail-fetch-state-out",
            _detail_fetch_state(),
            "--overrides-dir",
            _env("OFFICIAL_OVERRIDES_DIR", DEFAULT_OVERRIDES_DIR),
            *_network_flags(),
        ]
    )
    if changed_only:
        args.append("--changed-only")
    return args


def task_scrape_index() -> int:
    return _scrape(*_index_argv(_env("TTL", DEFAULT_TTL)))


def task_scrape_details() -> int:
    return _scrape(
        *_details_argv(
            input_path=_env("DETAILS_IN", DEFAULT_INDEX_OUT),
            ttl=_env("TTL", DEFAULT_TTL),
            changed_only=_env_flag("CHANGED_ONLY"),
        )
    )


def task_custom_parts() -> int:
    """カスタムパーツ一覧（1ページ）を取得し data/custom_parts.json を更新する。"""
    return _run_python_module(
        "ms_data.scraping.custom_parts",
        "--out",
        _env("CUSTOM_PARTS", paths.CUSTOM_PARTS.as_posix()),
        "--ttl",
        _env("TTL", DEFAULT_TTL),
        *_network_flags(),
    )


def task_scrape_all() -> int:
    return _scrape(
        *_details_argv(
            input_path=None,
            ttl=_env("TTL", DEFAULT_TTL),
            changed_only=_env_flag("CHANGED_ONLY"),
        )
    )


def task_detect_changed() -> int:
    args = [
        "detect-changed",
        "--in",
        _env("INDEX_OUT", DEFAULT_INDEX_OUT),
        "--out",
        _changed_index_out(),
        "--meta-out",
        _changed_meta_out(),
        "--reports-dir",
        _env("REPORTS_DIR", DEFAULT_REPORTS_DIR),
        "--msdata",
        _env("MSDATA", DEFAULT_MSDATA),
        "--freshness-window",
        _env("FRESHNESS_WINDOW", "1h"),
        "--detail-fetch-state",
        _detail_fetch_state(),
        "--overrides-dir",
        _env("OFFICIAL_OVERRIDES_DIR", DEFAULT_OVERRIDES_DIR),
        "--stale-detail-days",
        _env("STALE_DETAIL_DAYS", "14"),
        "--min-age-coverage",
        str(_env_float("MIN_AGE_COVERAGE", 0.95)),
        *_optional_arg("--previous-provenance", "PREVIOUS_PROVENANCE"),
        *_optional_arg("--now", "NOW"),
        *_switch("--force-full", "FORCE_FULL"),
        *_switch("--revalidate", "REVALIDATE"),
    ]
    return _scrape(*args)


def _load_detect_changed_outputs() -> tuple[list[dict], dict] | None:
    """detect-changed の出力 2 ファイルを読み、形が不正なら None（エラー出力済み）。"""
    try:
        changed_index = _load_json_file(Path(_changed_index_out()))
        meta = _load_json_file(Path(_changed_meta_out()))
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


def _fetch_changed_details(changed_index: list[dict], meta: dict, ttl: str) -> int:
    """候補ページの詳細を取得する。理由が recent_update のみなら --changed-only。"""
    use_changed_only = _can_use_changed_only(changed_index, meta) and not _env_flag(
        "NO_NET"
    )
    return _scrape(
        *_details_argv(
            input_path=_changed_index_out(),
            ttl="0s" if use_changed_only else ttl,
            changed_only=use_changed_only,
        )
    )


def _import_and_validate_if_details() -> int:
    """details 出力が空でなければ import-details → validate-strict。"""
    details_jsonl = Path(_env("DETAILS_OUT", DEFAULT_DETAILS_OUT))
    if not details_jsonl.exists() or details_jsonl.stat().st_size == 0:
        print("update-fast: details output is empty, skip import/validate")
        return 0

    rc = task_import_details()
    if rc != 0:
        return rc
    return task_validate_strict()


def task_update_fast() -> int:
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
    raw_out = _env_str("OFFICIAL_OVERRIDE_RAW_OUT")
    if raw_out:
        raw_path = Path(raw_out)
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        raw_path.write_text("[]\n", encoding="utf-8")
    audit_out = _env_str("SOURCE_SLOT_AUDIT_OUT")
    if audit_out:
        from ms_data.audit.source_slots import empty_audit

        audit_path = Path(audit_out)
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        audit_path.write_text(json.dumps(empty_audit()) + "\n", encoding="utf-8")

    rc = _scrape(*_index_argv(ttl))
    if rc != 0:
        return rc

    rc = task_detect_changed()
    if rc != 0:
        return rc

    outputs = _load_detect_changed_outputs()
    if outputs is None:
        return 1
    changed_index, meta = outputs

    # 候補ゼロ・全件取得失敗でも今回の空結果を保存し、前回の取得証拠を残さない。
    for path, empty in (
        (Path(_env("DETAILS_OUT", DEFAULT_DETAILS_OUT)), ""),
        (Path(_env("DETAILS_JSON", DEFAULT_DETAILS_JSON)), "[]\n"),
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


def task_labels() -> int:
    return _scrape(
        "labels",
        "--in",
        _env("INDEX_OUT", DEFAULT_INDEX_OUT),
        "--out",
        _env("LABELS_OUT", DEFAULT_LABELS_OUT),
        *_fetch_rate_limit_ttl(_env("TTL", DEFAULT_TTL)),
        *_network_flags(),
    )


# ---------------------------------------------------------------------------
# 取込・正規化
# ---------------------------------------------------------------------------


def task_update() -> int:
    input_path = _env_str("INPUT")
    return _run_python_module(
        "ms_data.pipeline.update_msdata", "-i", *([input_path] if input_path else [])
    )


def task_normalize() -> int:
    return _run_python_module("ms_data.pipeline.update_msdata", "-i")


def task_import_details() -> int:
    """details.jsonl → details.json 変換 → msData.json へマージ。"""
    details_jsonl = _env("DETAILS_OUT", DEFAULT_DETAILS_OUT)
    details_json = _env("DETAILS_JSON", DEFAULT_DETAILS_JSON)
    rc = _run_python_module(
        "ms_data.pipeline.jsonl_to_json", details_jsonl, details_json
    )
    if rc != 0:
        return rc
    return _run_python_module("ms_data.pipeline.update_msdata", "-i", details_json)


# ---------------------------------------------------------------------------
# レポート・プロビナンス・スナップショット
# ---------------------------------------------------------------------------


def task_report_diff() -> int:
    return _run_python_module(
        "ms_data.reporting.report_msdata_diff",
        "--old",
        _require_env("OLD"),
        "--new",
        _require_env("NEW"),
        "--out",
        _require_env("OUT"),
    )


def task_provenance() -> int:
    report_date = _report_date()
    args = [
        "--date",
        report_date,
        "--index",
        _env("INDEX_OUT", DEFAULT_INDEX_OUT),
        "--details-jsonl",
        _env("DETAILS_OUT", DEFAULT_DETAILS_OUT),
        "--details-json",
        _env("DETAILS_JSON", DEFAULT_DETAILS_JSON),
        "--msdata",
        _env("MSDATA", DEFAULT_MSDATA),
        "--diff",
        _diff_out(),
        "--html-dir",
        _env("HTML_DIR", DEFAULT_HTML_DIR),
        "--out",
        _provenance_out(),
        "--ttl",
        _env("TTL", DEFAULT_TTL),
        "--rate",
        str(_env_float("RATE", DEFAULT_RATE)),
        "--limit",
        str(_env_int("LIMIT", 0)),
        "--artifact-name",
        _env("RAW_ARTIFACT_NAME", f"raw-snapshot-{report_date}-run-local"),
        "--artifact-retention-days",
        str(_env_int("ARTIFACT_RETENTION_DAYS", 90)),
    ]
    return _run_python_module("ms_data.pipeline.generate_provenance", *args)


def task_snapshot() -> int:
    """プロビナンス生成後、取得物一式を tar.xz にアーカイブする。"""
    rc = task_provenance()
    if rc != 0:
        return rc

    snapshot_path = Path(_raw_snapshot_file())
    # 生成されなかったファイル（差分なしの diff・未指定の証跡）は create_snapshot が除外する。
    optional_evidence = (
        _env_str("SOURCE_SLOT_AUDIT_OUT"),
        _env_str("SOURCE_SLOT_REPORT_OUT"),
        _env_str("SOURCE_EXCERPT_FILE"),
        _env_str("OFFICIAL_OVERRIDE_RAW_OUT"),
    )
    files = [
        _env("HTML_DIR", DEFAULT_HTML_DIR),
        _env("INDEX_OUT", DEFAULT_INDEX_OUT),
        _env("DETAILS_OUT", DEFAULT_DETAILS_OUT),
        _env("DETAILS_JSON", DEFAULT_DETAILS_JSON),
        _detail_fetch_state(),
        _changed_meta_out(),
        _changed_index_out(),
        _provenance_out(),
        _diff_out(),
        *(path for path in optional_evidence if path),
    ]
    create_snapshot(snapshot_path, [Path(path) for path in files])
    print(f"snapshot created: {snapshot_path}")
    return 0


def task_restore_snapshot() -> int:
    return _run_python_module(
        "ms_data.pipeline.restore_snapshot",
        "--snapshot",
        _require_env("SNAPSHOT"),
        "--out-dir",
        _env("OUT_DIR", "."),
    )


def task_verify_snapshot_restore() -> int:
    return _run_python_module(
        "ms_data.validation.verify_snapshot_restore",
        "--root",
        _env("ROOT", "."),
    )


def task_atwiki_quality_report() -> int:
    report_date = _report_date()
    return _run_python_module(
        "ms_data.reporting.build_atwiki_quality_report",
        "--report-date",
        report_date,
        "--source-run-id",
        _env("GITHUB_RUN_ID", "local"),
        "--index",
        _env("INDEX_OUT", DEFAULT_INDEX_OUT),
        "--changed-index",
        _changed_index_out(),
        "--changed-meta",
        _changed_meta_out(),
        "--detail-fetch-state",
        _detail_fetch_state(),
        "--overrides-dir",
        _env("OFFICIAL_OVERRIDES_DIR", DEFAULT_OVERRIDES_DIR),
        "--details-json",
        _env("DETAILS_JSON", DEFAULT_DETAILS_JSON),
        "--details-jsonl",
        _env("DETAILS_OUT", DEFAULT_DETAILS_OUT),
        "--before-msdata",
        _env("BEFORE", paths.MSDATA_BEFORE.as_posix()),
        "--current-msdata",
        _env("MSDATA", DEFAULT_MSDATA),
        "--out",
        _report_out("ATWIKI_QUALITY_OUT", "atwiki_quality", "json"),
    )


# ---------------------------------------------------------------------------
# 監査
# ---------------------------------------------------------------------------


def task_audit_labels() -> int:
    return _run_python_module(
        "ms_data.audit.audit_labels",
        "--in",
        _env("LABELS_OUT", DEFAULT_LABELS_OUT),
        "--out",
        _report_out("AUDIT_LABELS_OUT", "label_audit", "md"),
    )


def task_audit_index() -> int:
    return _run_python_module(
        "ms_data.audit.audit_index_vs_msdata",
        "--index",
        _env("INDEX_OUT", DEFAULT_INDEX_OUT),
        "--ms",
        _env("MSDATA", DEFAULT_MSDATA),
        "--out",
        _report_out("AUDIT_INDEX_OUT", "index_ms_audit", "md"),
    )


def task_rollback_guard() -> int:
    args = [
        "--old",
        _require_env("OLD"),
        "--new",
        _require_env("NEW"),
        "--official-overrides-dir",
        _env("OFFICIAL_OVERRIDES_DIR", DEFAULT_OVERRIDES_DIR),
        "--out",
        _report_out("ROLLBACK_GUARD_OUT", "rollback_guard", "md"),
        *_switch("--fail-on-protected-rollback", "FAIL_ON_PROTECTED_ROLLBACK"),
    ]
    return _run_python_module("ms_data.audit.detect_msdata_rollbacks", *args)


def task_audit_official_overrides() -> int:
    args = [
        "--overrides-dir",
        _env("OFFICIAL_OVERRIDES_DIR", DEFAULT_OVERRIDES_DIR),
        "--current",
        _env("CURRENT", DEFAULT_MSDATA),
        "--index",
        _env("INDEX_OUT", DEFAULT_INDEX_OUT),
        "--detail-fetch-state",
        _detail_fetch_state(),
        "--changed-meta",
        _changed_meta_out(),
        "--out",
        _overrides_audit_out(),
        *_optional_arg("--raw", "RAW"),
        *_optional_arg("--before", "BEFORE"),
        *_optional_arg("--today", "TODAY"),
        *_switch("--fail-on-protected-rollback", "FAIL_ON_PROTECTED_ROLLBACK"),
        *_switch("--fail-on-remove-due", "FAIL_ON_REMOVE_DUE"),
        *_optional_arg("--source-slot-audit", "SOURCE_SLOT_AUDIT_OUT"),
    ]
    return _run_python_module("ms_data.audit.audit_official_overrides", *args)


def task_notify_override_due() -> int:
    """official_overrides 期限確認 Issue の作成・追記（同件数・同対象ならスキップ）。

    REVIEW_DUE / REMOVE_DUE / DUE_FINGERPRINT は監査の outputs を渡す。
    """
    report_date = _report_date()
    args = [
        "--repo",
        _require_env("GITHUB_REPOSITORY"),
        "--report-date",
        report_date,
        "--review-due",
        _env("REVIEW_DUE", "0"),
        "--remove-due",
        _env("REMOVE_DUE", "0"),
        "--audit-report",
        _overrides_audit_out(),
        "--run-url",
        _require_env("RUN_URL"),
        *_optional_arg("--due-fingerprint", "DUE_FINGERPRINT"),
        *_optional_arg("--step-summary", "GITHUB_STEP_SUMMARY"),
    ]
    return _run_python_module("ms_data.gh.notify_override_due", *args)


def task_audit_field_completeness() -> int:
    args = [
        "--msdata",
        _env("MSDATA", DEFAULT_MSDATA),
        "--allowlist",
        _env(
            "FIELD_COMPLETENESS_ALLOWLIST",
            DEFAULT_FIELD_COMPLETENESS_ALLOWLIST,
        ),
        "--out",
        _report_out("FIELD_COMPLETENESS_OUT", "field_completeness", "md"),
        *_optional_arg("--today", "TODAY"),
        *_switch("--fail-on-findings", "FAIL_ON_FINDINGS"),
    ]
    return _run_python_module("ms_data.audit.audit_field_completeness", *args)


TASKS: dict[str, Callable[[], int]] = {
    "help": task_help,
    "setup": task_setup,
    "format": task_format,
    "format-check": task_format_check,
    "lint": task_lint,
    "test": task_test,
    "test-cov": task_test_cov,
    "validate": task_validate,
    "validate-strict": task_validate_strict,
    "update": task_update,
    "normalize": task_normalize,
    "ci": task_ci,
    "scrape-index": task_scrape_index,
    "scrape-details": task_scrape_details,
    "scrape-all": task_scrape_all,
    "custom-parts": task_custom_parts,
    "validate-custom-parts": task_validate_custom_parts,
    "detect-changed": task_detect_changed,
    "update-fast": task_update_fast,
    "import-details": task_import_details,
    "labels": task_labels,
    "audit-labels": task_audit_labels,
    "report-diff": task_report_diff,
    "provenance": task_provenance,
    "snapshot": task_snapshot,
    "restore-snapshot": task_restore_snapshot,
    "verify-snapshot-restore": task_verify_snapshot_restore,
    "audit-index": task_audit_index,
    "rollback-guard": task_rollback_guard,
    "audit-official-overrides": task_audit_official_overrides,
    "audit-field-completeness": task_audit_field_completeness,
    "notify-override-due": task_notify_override_due,
    "validate-official-overrides-schema": task_validate_official_overrides_schema,
    "validate-weapons": task_validate_weapons,
    "update-weapons": task_update_weapons,
    "atwiki-quality-report": task_atwiki_quality_report,
    "validate-report-contract": task_validate_report_contract,
    "validate-generated-reports": task_validate_generated_reports,
}


def main(argv: list[str] | None = None) -> int:
    args = list(argv or sys.argv[1:])
    if not args or args[0] in {"-h", "--help"}:
        return task_help()

    target = args[0]
    if target not in TASKS:
        print(f"ERROR: unknown target: {target}", file=sys.stderr)
        print("Available targets:", file=sys.stderr)
        for name in sorted(TASKS):
            print(f"  - {name}", file=sys.stderr)
        return 2

    for extra in args[1:]:
        if "=" not in extra:
            print(f"ERROR: unsupported argument: {extra}", file=sys.stderr)
            return 2
        key, value = extra.split("=", 1)
        os.environ[key] = value

    return TASKS[target]()


if __name__ == "__main__":
    raise SystemExit(main())
