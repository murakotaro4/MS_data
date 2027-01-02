#!/usr/bin/env python3
"""タスクランナー: `uv run python -m ms_data.tasks <target>` の実装。

各 task_* 関数が1ターゲットに対応し、環境変数で入出力パスや動作を
上書きできる（例: `MSDATA=path/to.json uv run python -m ms_data.tasks validate`）。
ターゲット一覧は TASKS（または `tasks help`）を参照。
実処理は各モジュールにあり、ここでは環境変数を CLI 引数へ写して
サブプロセスとして起動するだけ（判定・アーカイブ等のロジックは持たない）。
"""
from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

from ms_data.core import paths, task_runner
from ms_data.core.dates import today_jst
from ms_data.core.env import env_flag, env_float, env_int, env_str
from ms_data.core.task_runner import env, network_flags, require_env
from ms_data.pipeline import update_fast
from ms_data.pipeline.restore_snapshot import create_snapshot
from ms_data.scraping.defaults import DEFAULT_RATE, DEFAULT_TTL

# ---------------------------------------------------------------------------
# レポート出力パス解決
# ---------------------------------------------------------------------------


def _report_date() -> str:
    return env("REPORT_DATE", today_jst())


def _report_out(env_name: str, prefix: str, ext: str) -> str:
    report_date = _report_date()
    reports_dir = env("REPORTS_DIR", paths.REPORTS_DIR)
    return env(
        env_name,
        f"{paths.reports_month_dir(report_date, base_dir=reports_dir)}/{prefix}_{report_date}.{ext}",
    )


def _provenance_out() -> str:
    return _report_out("PROVENANCE_OUT", "provenance", "json")


def _diff_out() -> str:
    return _report_out("DIFF_OUT", "diff_msdata", "md")


def _raw_snapshot_file() -> str:
    return env("RAW_SNAPSHOT_FILE", f"raw_snapshot_{_report_date()}_runlocal.tar.xz")


# ---------------------------------------------------------------------------
# 開発ツール・品質チェック
# ---------------------------------------------------------------------------


def task_help() -> int:
    for name in sorted(TASKS):
        print(name)
    return 0


def task_format() -> int:
    return task_runner.run_python_module("black", ".")


def task_format_check() -> int:
    rc = task_runner.run_python_module("black", "--check", ".")
    if rc != 0:
        print(
            "ERROR: black フォーマット差分があります。"
            "`uv run python -m ms_data.tasks format`（または `uv run black .`）"
            "を実行してください。",
            file=sys.stderr,
        )
    return rc


def task_lint() -> int:
    return task_runner.run_python_module("ruff", "check", ".")


def task_test_cov() -> int:
    # 計測対象・レポート形式は pyproject.toml の [tool.coverage.*] に一元管理
    return task_runner.run_python_module("pytest", "-q", "--cov")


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
    return task_runner.run_python_module(
        "ms_data.validation.validate_msdata", env("MSDATA", paths.MSDATA)
    )


def task_validate_official_overrides_schema() -> int:
    return task_runner.run_python_module(
        "ms_data.validation.validate_official_overrides_schema",
        "--overrides-dir",
        env("OFFICIAL_OVERRIDES_DIR", paths.OFFICIAL_OVERRIDES_DIR),
        "--schema",
        env("OFFICIAL_OVERRIDES_SCHEMA", paths.OFFICIAL_OVERRIDES_SCHEMA),
    )


def task_validate_custom_parts() -> int:
    return task_runner.run_python_module(
        "ms_data.validation.validate_custom_parts",
        env("CUSTOM_PARTS", paths.CUSTOM_PARTS),
    )


def task_validate_weapons() -> int:
    """data/weapons.json（兵装名の一覧）のスキーマ・意味検証。"""
    return task_runner.run_python_module(
        "ms_data.validation.validate_weapons",
        env("WEAPONS", paths.WEAPONS_JSON),
        "--schema",
        env("WEAPONS_SCHEMA", paths.WEAPONS_SCHEMA),
    )


def task_update_weapons() -> int:
    """取得済みの機体ページ HTML から data/weapons.json を更新する（追加取得なし）。"""
    return task_runner.run_python_module(
        "ms_data.pipeline.update_weapons",
        "--index",
        env("INDEX_OUT", paths.INDEX_JSON),
        "--html-dir",
        env("HTML_DIR", paths.HTML_CACHE_DIR),
        "--weapons",
        env("WEAPONS", paths.WEAPONS_JSON),
    )


def task_validate_report_contract() -> int:
    return task_runner.run_python_module(
        "ms_data.validation.validate_report_contract",
        "--mode",
        env("MODE", "ci"),
        "--manifest",
        env("REPORTS_MANIFEST", paths.REPORTS_MANIFEST),
        "--reports-dir",
        env("REPORTS_DIR", paths.REPORTS_DIR),
        "--report-date",
        env("REPORT_DATE", ""),
        "--source-run-id",
        env("SOURCE_RUN_ID", ""),
        "--head-ref",
        env("HEAD_REF", ""),
        "--diff-path",
        env("DIFF_PATH", ""),
        "--provenance-path",
        env("PROVENANCE_PATH", ""),
        "--artifact-name",
        env("ARTIFACT_NAME", ""),
        "--snapshot-file",
        env("SNAPSHOT_FILE", ""),
        "--release-tag",
        env("RELEASE_TAG", ""),
    )


def task_validate_generated_reports() -> int:
    return task_runner.run_python_module(
        "ms_data.validation.validate_generated_reports",
        "--reports-dir",
        env("REPORTS_DIR", paths.REPORTS_DIR),
        "--schema-dir",
        env("REPORT_SCHEMA_DIR", paths.REPORT_SCHEMAS_DIR),
    )


# ---------------------------------------------------------------------------
# スクレイピング・正規化
# ---------------------------------------------------------------------------


def task_scrape_index() -> int:
    return update_fast.run_scrape(*update_fast.index_argv(env("TTL", DEFAULT_TTL)))


def task_scrape_details() -> int:
    return update_fast.run_scrape(
        *update_fast.details_argv(
            input_path=env("DETAILS_IN", paths.INDEX_JSON),
            ttl=env("TTL", DEFAULT_TTL),
            changed_only=env_flag("CHANGED_ONLY"),
        )
    )


def task_custom_parts() -> int:
    """カスタムパーツ一覧（1ページ）を取得し data/custom_parts.json を更新する。"""
    return task_runner.run_python_module(
        "ms_data.scraping.custom_parts",
        "--out",
        env("CUSTOM_PARTS", paths.CUSTOM_PARTS),
        "--ttl",
        env("TTL", DEFAULT_TTL),
        *network_flags(),
    )


def task_labels() -> int:
    return update_fast.run_scrape(
        "labels",
        "--in",
        env("INDEX_OUT", paths.INDEX_JSON),
        "--out",
        env("LABELS_OUT", paths.LABELS_RAW_JSONL),
        *update_fast.fetch_rate_limit_ttl(env("TTL", DEFAULT_TTL)),
        *network_flags(),
    )


def task_normalize() -> int:
    return task_runner.run_python_module("ms_data.pipeline.update_msdata", "-i")


# ---------------------------------------------------------------------------
# レポート・プロビナンス・スナップショット
# ---------------------------------------------------------------------------


def task_provenance() -> int:
    report_date = _report_date()
    args = [
        "--date",
        report_date,
        "--index",
        env("INDEX_OUT", paths.INDEX_JSON),
        "--details-jsonl",
        env("DETAILS_OUT", paths.DETAILS_JSONL),
        "--details-json",
        env("DETAILS_JSON", paths.DETAILS_JSON),
        "--msdata",
        env("MSDATA", paths.MSDATA),
        "--diff",
        _diff_out(),
        "--html-dir",
        env("HTML_DIR", paths.HTML_CACHE_DIR),
        "--out",
        _provenance_out(),
        "--ttl",
        env("TTL", DEFAULT_TTL),
        "--rate",
        str(env_float("RATE", DEFAULT_RATE)),
        "--limit",
        str(env_int("LIMIT", 0)),
        "--artifact-name",
        env("RAW_ARTIFACT_NAME", f"raw-snapshot-{report_date}-run-local"),
        "--artifact-retention-days",
        str(env_int("ARTIFACT_RETENTION_DAYS", 90)),
    ]
    return task_runner.run_python_module("ms_data.pipeline.generate_provenance", *args)


def task_snapshot() -> int:
    """プロビナンス生成後、取得物一式を tar.xz にアーカイブする。"""
    rc = task_provenance()
    if rc != 0:
        return rc

    snapshot_path = Path(_raw_snapshot_file())
    # 生成されなかったファイル（差分なしの diff・未指定の証跡）は create_snapshot が除外する。
    optional_evidence = (
        env_str("SOURCE_SLOT_AUDIT_OUT"),
        env_str("SOURCE_SLOT_REPORT_OUT"),
        env_str("SOURCE_EXCERPT_FILE"),
        env_str("OFFICIAL_OVERRIDE_RAW_OUT"),
    )
    files = [
        env("HTML_DIR", paths.HTML_CACHE_DIR),
        env("INDEX_OUT", paths.INDEX_JSON),
        env("DETAILS_OUT", paths.DETAILS_JSONL),
        env("DETAILS_JSON", paths.DETAILS_JSON),
        update_fast.detail_fetch_state(),
        update_fast.changed_meta_out(),
        update_fast.changed_index_out(),
        _provenance_out(),
        _diff_out(),
        *(path for path in optional_evidence if path),
    ]
    create_snapshot(snapshot_path, [Path(path) for path in files])
    print(f"snapshot created: {snapshot_path}")
    return 0


def task_restore_snapshot() -> int:
    return task_runner.run_python_module(
        "ms_data.pipeline.restore_snapshot",
        "--snapshot",
        require_env("SNAPSHOT"),
        "--out-dir",
        env("OUT_DIR", "."),
    )


def task_verify_snapshot_restore() -> int:
    return task_runner.run_python_module(
        "ms_data.validation.verify_snapshot_restore",
        "--root",
        env("ROOT", "."),
    )


# ---------------------------------------------------------------------------
# 監査
# ---------------------------------------------------------------------------


def task_audit_labels() -> int:
    return task_runner.run_python_module(
        "ms_data.audit.audit_labels",
        "--in",
        env("LABELS_OUT", paths.LABELS_RAW_JSONL),
        "--out",
        _report_out("AUDIT_LABELS_OUT", "label_audit", "md"),
    )


def task_audit_index() -> int:
    return task_runner.run_python_module(
        "ms_data.audit.audit_index_vs_msdata",
        "--index",
        env("INDEX_OUT", paths.INDEX_JSON),
        "--ms",
        env("MSDATA", paths.MSDATA),
        "--out",
        _report_out("AUDIT_INDEX_OUT", "index_ms_audit", "md"),
    )


TASKS: dict[str, Callable[[], int]] = {
    "help": task_help,
    "format": task_format,
    "format-check": task_format_check,
    "lint": task_lint,
    "test-cov": task_test_cov,
    "validate": task_validate,
    "validate-strict": update_fast.validate_strict,
    "normalize": task_normalize,
    "ci": task_ci,
    "scrape-index": task_scrape_index,
    "scrape-details": task_scrape_details,
    "custom-parts": task_custom_parts,
    "validate-custom-parts": task_validate_custom_parts,
    "detect-changed": update_fast.run_detect_changed,
    "update-fast": update_fast.run_update_fast,
    "import-details": update_fast.import_details,
    "labels": task_labels,
    "audit-labels": task_audit_labels,
    "provenance": task_provenance,
    "snapshot": task_snapshot,
    "restore-snapshot": task_restore_snapshot,
    "verify-snapshot-restore": task_verify_snapshot_restore,
    "audit-index": task_audit_index,
    "validate-official-overrides-schema": task_validate_official_overrides_schema,
    "validate-weapons": task_validate_weapons,
    "update-weapons": task_update_weapons,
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
