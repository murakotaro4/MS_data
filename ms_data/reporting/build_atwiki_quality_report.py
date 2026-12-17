"""atwiki 取得品質の監視レポートを JSON で出力する。"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from ms_data.audit.audit_official_overrides import build_audit
from ms_data.core import paths
from ms_data.core.json_io import (
    load_json_dict_or_default,
    load_json_list_or_default,
)
from ms_data.core.paths import OFFICIAL_OVERRIDES_DIR
from ms_data.gh.outputs import append_step_summary, write_github_output
from ms_data.pipeline import update_msdata
from ms_data.pipeline.override_review import load_lifecycle_metadata, parse_date
from ms_data.reporting import report_msdata_diff


def _count_jsonl(path: Path | None) -> int:
    if path is None or not path.exists():
        return 0
    with path.open(encoding="utf-8") as f:
        return sum(1 for line in f if line.strip())


def _records_index(path: Path | None) -> dict[str, dict[str, Any]]:
    data = load_json_list_or_default(path)
    if not data:
        return {}
    indexed, _, _ = report_msdata_diff.index_by_name(data)
    return indexed


def _url(item: dict[str, Any]) -> str:
    value = item.get("url")
    return value if isinstance(value, str) else ""


def _parse_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None


def _candidate_count(value: Any, fallback: int) -> int:
    """検出メタの candidate_count を整数にする（読めない値は fallback）。

    壊れた検出メタ（null・数値でない文字列・非有限値）で品質レポートの生成ごと
    落とさないため。整数として読める値の扱いは変えない。
    """
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return fallback


def _dict_or_empty(value: Any) -> dict[str, Any]:
    """dict ならそのまま、それ以外（壊れたファイルの null・配列等）は空 dict。"""
    return value if isinstance(value, dict) else {}


def _is_current_attempt(entry: dict[str, Any], run_started_at: datetime | None) -> bool:
    if run_started_at is None:
        return True
    attempted_at = _parse_datetime(entry.get("attempted_at"))
    if attempted_at is None:
        return False
    return attempted_at >= run_started_at


def _is_failed_fetch(entry: dict[str, Any]) -> bool:
    return entry.get("ok") is False or bool(entry.get("error"))


def _warning(
    warning_id: str,
    message: str,
    *,
    observed: int | float,
    threshold: int | float,
) -> dict[str, Any]:
    return {
        "id": warning_id,
        "severity": "warning",
        "message": message,
        "observed": observed,
        "threshold": threshold,
    }


def evaluate_quality_warnings(
    report: dict[str, Any],
    *,
    max_failure_rate: float,
    min_detail_record_ratio: float,
    full_diff_warning_count: int,
) -> list[dict[str, Any]]:
    detail_fetch = report.get("detail_fetch", {})
    details = report.get("details", {})
    msdata_diff = report.get("msdata_diff", {})
    index = report.get("index", {})
    warnings: list[dict[str, Any]] = []

    attempted = int(detail_fetch.get("attempted_url_count", 0) or 0)
    failed = int(detail_fetch.get("failed_url_count", 0) or 0)
    if attempted > 0:
        failure_rate = failed / attempted
        if failure_rate > max_failure_rate:
            warnings.append(
                _warning(
                    "high_failure_rate",
                    "詳細ページの取得失敗と解析例外の割合がしきい値を超えています。",
                    observed=round(failure_rate, 6),
                    threshold=max_failure_rate,
                )
            )

        jsonl_records = int(details.get("jsonl_records", 0) or 0)
        detail_record_ratio = jsonl_records / attempted
        if detail_record_ratio < min_detail_record_ratio:
            warnings.append(
                _warning(
                    "low_detail_record_ratio",
                    "候補URL数に対して詳細レコード数が少なすぎます。",
                    observed=round(detail_record_ratio, 6),
                    threshold=min_detail_record_ratio,
                )
            )

    repeated = detail_fetch.get("repeated_parse_failures")
    if repeated:
        warnings.append(
            _warning(
                "repeated_parse_failure",
                "詳細ページを取得後、2回以上続けて解析に失敗した機体があります。",
                observed=len(repeated),
                threshold=0,
            )
        )

    changed_total = sum(
        int(msdata_diff.get(key, 0) or 0) for key in ("added", "removed", "changed")
    )
    # 週次再検証（revalidate）も日曜の広域更新なので、full と同様に大量差分を警告する
    wide_update = bool(index.get("full_update")) or index.get("mode") == "revalidate"
    if wide_update and changed_total >= full_diff_warning_count:
        warnings.append(
            _warning(
                "large_full_update_diff",
                "full/再検証更新の msData 差分件数がしきい値以上です。",
                observed=changed_total,
                threshold=full_diff_warning_count,
            )
        )

    missing_evidence = int(
        report.get("official_overrides", {}).get("missing_evidence_count", 0)
    )
    if missing_evidence:
        warnings.append(
            _warning(
                "official_override_evidence_missing",
                "期限到達したoverrideに今回の取得証拠が不足しています。撤去可否は監査の取得状態を確認してください。",
                observed=missing_evidence,
                threshold=0,
            )
        )
    return warnings


def _append_step_summary(report: dict[str, Any], path: Path | None) -> None:
    warnings = report.get("warnings", [])
    detail_fetch = report["detail_fetch"]
    msdata_diff = report["msdata_diff"]
    fetch_totals = report.get("fetch", {}).get("totals", {})
    lines = [
        "### atwiki 取得品質",
        f"- warnings: {len(warnings)}",
        f"- attempted_url_count: {detail_fetch['attempted_url_count']}",
        f"- successful_url_count: {detail_fetch['successful_url_count']}",
        f"- failed_url_count: {detail_fetch['failed_url_count']}",
        f"- cache_utilization: {detail_fetch['cache_utilization']}",
        (
            "- msdata_diff: "
            f"+{msdata_diff['added']} -{msdata_diff['removed']} "
            f"~{msdata_diff['changed']}"
        ),
    ]
    if fetch_totals:
        lines.append(
            "- fetch: "
            f"requests={fetch_totals.get('network_requests', 0)} "
            f"status_200={fetch_totals.get('status_200', 0)} "
            f"status_304={fetch_totals.get('status_304', 0)} "
            f"failures={fetch_totals.get('failures', 0)} "
            f"body_bytes={fetch_totals.get('body_bytes', 0)} "
            f"duration_seconds={fetch_totals.get('duration_seconds', 0)}"
        )
    for warning in warnings:
        lines.append(f"- warning[{warning['id']}]: {warning['message']}")
    append_step_summary(lines, path)


def _warning_summary(warnings: list[dict[str, Any]]) -> str:
    if not warnings:
        return "なし"
    return "; ".join(str(item["id"]) for item in warnings)


def build_report(
    *,
    report_date: str,
    source_run_id: str,
    index_path: Path,
    changed_index_path: Path,
    changed_meta_path: Path,
    detail_fetch_state_path: Path,
    details_json_path: Path,
    details_jsonl_path: Path,
    before_msdata_path: Path | None,
    current_msdata_path: Path | None,
    fetch_stats_path: Path | None = None,
    overrides_dir: Path = OFFICIAL_OVERRIDES_DIR,
    full_update: bool = False,
    max_failure_rate: float = 0.10,
    min_detail_record_ratio: float = 0.80,
    full_diff_warning_count: int = 200,
) -> dict[str, Any]:
    index_data = load_json_list_or_default(index_path)
    changed_index = load_json_list_or_default(changed_index_path)
    changed_meta = load_json_dict_or_default(changed_meta_path)
    detail_state = load_json_dict_or_default(detail_fetch_state_path)
    detail_items = detail_state.get("items", detail_state)
    if not isinstance(detail_items, dict):
        detail_items = {}
    run_started_at = _parse_datetime(detail_state.get("run_started_at"))

    candidate_urls = {_url(item) for item in changed_index if isinstance(item, dict)}
    candidate_urls.discard("")
    candidate_count = _candidate_count(
        changed_meta.get("candidate_count", len(candidate_urls)), len(candidate_urls)
    )
    attempted_url_count = len(candidate_urls) if candidate_urls else candidate_count

    if candidate_urls:
        candidate_state_entries = [
            entry
            for url, entry in detail_items.items()
            if isinstance(entry, dict)
            and url in candidate_urls
            and _is_current_attempt(entry, run_started_at)
        ]
    elif candidate_count > 0:
        candidate_state_entries = [
            entry
            for entry in detail_items.values()
            if isinstance(entry, dict) and _is_current_attempt(entry, run_started_at)
        ]
    else:
        candidate_state_entries = []
    http_status_counts: Counter[str] = Counter()
    repeated_parse_failures: set[str] = set()
    parse_exception_count = 0
    for entry in candidate_state_entries:
        status = entry.get("http_status")
        key = str(status) if status is not None else "unknown"
        http_status_counts[key] += 1
        if entry.get("failure_stage") == "parse_failed" and _is_failed_fetch(entry):
            parse_exception_count += 1
        name = entry.get("name")
        if (
            entry.get("repeated_parse_failure") is True
            and isinstance(name, str)
            and name.strip()
        ):
            repeated_parse_failures.add(name.strip())

    failed_attempt_count = sum(
        1 for entry in candidate_state_entries if _is_failed_fetch(entry)
    )
    successful_url_count = len(candidate_state_entries) - failed_attempt_count
    failed_url_count = failed_attempt_count + max(
        0, attempted_url_count - len(candidate_state_entries)
    )
    conditional_cache_hit_count = http_status_counts.get("304", 0)
    cache_utilization = (
        conditional_cache_hit_count / successful_url_count
        if successful_url_count
        else 0.0
    )

    before_index = _records_index(before_msdata_path)
    current_index = _records_index(current_msdata_path)
    if before_index and current_index:
        old_count, new_count, added, removed, changed = report_msdata_diff.diff_summary(
            before_index, current_index
        )
    else:
        old_count = new_count = added = removed = changed = 0

    details_json_count = len(load_json_list_or_default(details_json_path))
    fetch_stats = load_json_dict_or_default(fetch_stats_path)

    report: dict[str, Any] = {
        "schema_version": "1",
        "report_date": report_date,
        "source_run_id": source_run_id,
        "index": {
            "total_count": len(index_data),
            "candidate_count": candidate_count,
            "full_update": bool(full_update),
            "mode": changed_meta.get("mode") or "fast",
            "fast_path": bool(changed_meta.get("fast_path", False)),
            "fallback_reason": changed_meta.get("fallback_reason") or "none",
            "age_coverage": changed_meta.get("age_coverage", 0.0),
            "reason_counts": changed_meta.get("reason_counts", {}),
            # 通知メールが検出時と同じしきい値で読み取り率を判定するために残す。
            "min_age_coverage": changed_meta.get("min_age_coverage"),
        },
        "fetch": {
            # 壊れた fetch_stats.json の非 dict 値は空にする（Step Summary や
            # 通知メールが dict 前提で読むため）。
            "totals": _dict_or_empty(fetch_stats.get("totals")),
            "phases": _dict_or_empty(fetch_stats.get("phases")),
        },
        "detail_fetch": {
            "attempted_url_count": attempted_url_count,
            "successful_url_count": successful_url_count,
            "failed_url_count": failed_url_count,
            "parse_exception_count": parse_exception_count,
            "repeated_parse_failures": sorted(repeated_parse_failures),
            "http_status_counts": dict(sorted(http_status_counts.items())),
            "conditional_cache_hit_count": conditional_cache_hit_count,
            "cache_utilization": round(cache_utilization, 6),
            "state_entry_count": len(detail_items),
        },
        "details": {
            "json_records": details_json_count,
            "jsonl_records": _count_jsonl(details_jsonl_path),
        },
        "msdata_diff": {
            "old_count": old_count,
            "new_count": new_count,
            "added": added,
            "removed": removed,
            "changed": changed,
        },
    }
    rows, _, _ = build_audit(
        overrides=update_msdata.load_official_overrides(overrides_dir),
        current_records=current_index,
        raw_records={},
        before_records=before_index,
        lifecycle_metadata=load_lifecycle_metadata(overrides_dir),
        today=parse_date(report_date),
        index=index_data,
        fetch_state=detail_state,
        selection_time=changed_meta.get("generated_at"),
    )
    due_rows = [row for row in rows if row["lifecycle"] == "remove_due"]
    evidence_counts = Counter(row["evidence_status"] for row in due_rows)
    report["official_overrides"] = {
        "remove_due_count": len(due_rows),
        "evidence_counts": dict(evidence_counts),
        "missing_evidence_count": sum(
            count
            for status, count in evidence_counts.items()
            if status not in {"match", "mismatch"}
        ),
    }
    report["warnings"] = evaluate_quality_warnings(
        report,
        max_failure_rate=max_failure_rate,
        min_detail_record_ratio=min_detail_record_ratio,
        full_diff_warning_count=full_diff_warning_count,
    )
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-date", required=True)
    parser.add_argument("--source-run-id", required=True)
    parser.add_argument("--index", type=Path, default=paths.INDEX_JSON)
    parser.add_argument("--changed-index", type=Path, default=paths.CHANGED_INDEX_JSON)
    parser.add_argument(
        "--changed-meta", type=Path, default=paths.CHANGED_INDEX_META_JSON
    )
    parser.add_argument(
        "--detail-fetch-state",
        type=Path,
        default=paths.DETAIL_FETCH_STATE_JSON,
    )
    parser.add_argument("--details-json", type=Path, default=paths.DETAILS_JSON)
    parser.add_argument("--details-jsonl", type=Path, default=paths.DETAILS_JSONL)
    parser.add_argument("--before-msdata", type=Path, default=None)
    parser.add_argument("--current-msdata", type=Path, default=paths.MSDATA)
    parser.add_argument("--fetch-stats", type=Path, default=paths.FETCH_STATS_JSON)
    parser.add_argument("--overrides-dir", type=Path, default=OFFICIAL_OVERRIDES_DIR)
    parser.add_argument("--full-update", action="store_true")
    parser.add_argument("--max-failure-rate", type=float, default=0.10)
    parser.add_argument("--min-detail-record-ratio", type=float, default=0.80)
    parser.add_argument("--full-diff-warning-count", type=int, default=200)
    parser.add_argument("--github-output", type=Path, default=None)
    parser.add_argument("--step-summary", type=Path, default=None)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)

    report = build_report(
        report_date=args.report_date,
        source_run_id=args.source_run_id,
        index_path=args.index,
        changed_index_path=args.changed_index,
        changed_meta_path=args.changed_meta,
        detail_fetch_state_path=args.detail_fetch_state,
        details_json_path=args.details_json,
        details_jsonl_path=args.details_jsonl,
        before_msdata_path=args.before_msdata,
        current_msdata_path=args.current_msdata,
        fetch_stats_path=args.fetch_stats,
        full_update=args.full_update,
        overrides_dir=args.overrides_dir,
        max_failure_rate=args.max_failure_rate,
        min_detail_record_ratio=args.min_detail_record_ratio,
        full_diff_warning_count=args.full_diff_warning_count,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    warnings = report["warnings"]
    if args.github_output is not None:
        write_github_output(
            args.github_output,
            {
                "warning_count": len(warnings),
                "warning_summary": _warning_summary(warnings),
            },
        )
    _append_step_summary(report, args.step_summary)
    print(f"atwiki quality report: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
