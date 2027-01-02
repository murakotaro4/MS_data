from pathlib import Path
from typing import Any

import pytest

from ms_data.reporting.build_atwiki_quality_report import (
    build_report,
    evaluate_quality_warnings,
    main,
)

from helpers import read_json, write_json

_OMIT = object()
_ITEM_A = {"name": "A", "url": "https://example.test/a"}
_ITEM_B = {"name": "B", "url": "https://example.test/b"}
# (inputs キー, tmp_path からの相対パス, CLI フラグ, build_report 引数名)
_JSON_INPUT_SPECS = (
    ("index", "cache/index.json", "--index", "index_path"),
    (
        "changed_index",
        "cache/index_changed.json",
        "--changed-index",
        "changed_index_path",
    ),
    (
        "changed_meta",
        "cache/index_changed_meta.json",
        "--changed-meta",
        "changed_meta_path",
    ),
    (
        "detail_fetch_state",
        "cache/detail_fetch_state.json",
        "--detail-fetch-state",
        "detail_fetch_state_path",
    ),
    ("details_json", "cache/details.json", "--details-json", "details_json_path"),
)


def _seed_inputs(tmp_path: Path, **inputs: Any) -> dict[str, Path | None]:
    paths_map: dict[str, Path | None] = {}
    for key, rel, _, _ in _JSON_INPUT_SPECS:
        path = tmp_path / rel
        if inputs.get(key) is not None:
            write_json(path, inputs[key])
        paths_map[key] = path
    jsonl_path = tmp_path / "cache/details.jsonl"
    if (details_jsonl := inputs.get("details_jsonl")) is not None:
        jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        jsonl_path.write_text(details_jsonl, encoding="utf-8")
    paths_map["details_jsonl"] = jsonl_path
    for key in ("before", "current"):
        data = inputs.get(key)
        path = tmp_path / f"{key}.json" if data is not None else None
        if path is not None:
            write_json(path, data)
        paths_map[key] = path
    if (fetch_stats := inputs.get("fetch_stats", _OMIT)) is not _OMIT:
        stats_path = tmp_path / "cache/fetch_stats.json"
        if fetch_stats is not None:
            write_json(stats_path, fetch_stats)
        paths_map["fetch_stats"] = stats_path
    return paths_map


def _build_fixture_report(
    tmp_path: Path,
    *,
    report_date: str = "20260531",
    source_run_id: str = "12345",
    report_kwargs: dict[str, Any] | None = None,
    **inputs: Any,
) -> dict[str, Any]:
    p = _seed_inputs(tmp_path, **inputs)
    extra = dict(report_kwargs or {})
    if "fetch_stats" in p:
        extra["fetch_stats_path"] = p["fetch_stats"]
    return build_report(
        report_date=report_date,
        source_run_id=source_run_id,
        **{arg: p[key] for key, _, _, arg in _JSON_INPUT_SPECS},
        details_jsonl_path=p["details_jsonl"],
        before_msdata_path=p["before"],
        current_msdata_path=p["current"],
        **extra,
    )


def _run_report_cli(
    tmp_path: Path,
    *,
    report_date: str = "20260531",
    out: Path | None = None,
    with_gh_output: bool = False,
    with_summary: bool = False,
    extra_args: list[str] | None = None,
    **overrides: Any,
) -> tuple[int, dict[str, Any], str, str]:
    defaults: dict[str, Any] = {
        "index": [_ITEM_A],
        "changed_index": [_ITEM_A],
        "changed_meta": {"candidate_count": 1, "fast_path": True, "reason_counts": {}},
        "detail_fetch_state": {"items": {}},
        "details_json": [{"MS名": "A_LV1"}],
        "details_jsonl": '{"MS名":"A_LV1"}\n',
        "current": [{"MS名": "A_LV1", "HP": 100}],
        "fetch_stats": None,
        **overrides,
    }
    p = _seed_inputs(tmp_path, **defaults)
    out_path = out or tmp_path / "report.json"
    gh_output, summary = tmp_path / "gh_output.txt", tmp_path / "summary.md"
    argv = [
        "--report-date",
        report_date,
        "--source-run-id",
        "1",
        "--out",
        str(out_path),
    ]
    for key, _, flag, _ in _JSON_INPUT_SPECS:
        argv.extend([flag, str(p[key])])
    argv.extend(
        [
            "--details-jsonl", str(p["details_jsonl"]),
            "--current-msdata", str(p["current"]),
            "--fetch-stats", str(p["fetch_stats"]),
            "--overrides-dir", str(tmp_path / "no_overrides"),
            *(extra_args or []),
        ]
    )  # fmt: skip
    if with_gh_output:
        argv.extend(["--github-output", str(gh_output)])
    if with_summary:
        argv.extend(["--step-summary", str(summary)])
    rc = main(argv)
    return (
        rc,
        read_json(out_path),
        gh_output.read_text(encoding="utf-8") if with_gh_output else "",
        summary.read_text(encoding="utf-8") if with_summary else "",
    )


def test_build_atwiki_quality_report_counts_fetch_quality_and_diff(tmp_path):
    report = _build_fixture_report(
        tmp_path,
        index=[_ITEM_A, _ITEM_B],
        changed_index=[_ITEM_A, _ITEM_B],
        changed_meta={
            "candidate_count": 2,
            "fast_path": True,
            "fallback_reason": "",
            "age_coverage": 1.0,
            "min_age_coverage": 0.9,
            "reason_counts": {"recent_update": 2},
        },
        detail_fetch_state={"items": {"https://example.test/a": {"http_status": 304}}},
        details_json=[{"MS名": "A_LV1"}, {"MS名": "B_LV1"}],
        details_jsonl='{"MS名":"A_LV1"}\n{"MS名":"B_LV1"}\n',
        before=[{"MS名": "A_LV1", "HP": 100}],
        current=[{"MS名": "A_LV1", "HP": 120}, {"MS名": "B_LV1", "HP": 100}],
    )
    assert report["index"]["total_count"] == 2
    assert report["index"]["candidate_count"] == 2
    assert report["index"]["min_age_coverage"] == 0.9
    assert report["detail_fetch"]["attempted_url_count"] == 2
    assert report["detail_fetch"]["successful_url_count"] == 1
    assert report["detail_fetch"]["failed_url_count"] == 1
    assert report["detail_fetch"]["conditional_cache_hit_count"] == 1
    assert report["warnings"][0]["id"] == "high_failure_rate"
    assert report["details"]["json_records"] == 2
    assert report["details"]["jsonl_records"] == 2
    assert report["msdata_diff"] == {
        "old_count": 1,
        "new_count": 2,
        "added": 1,
        "removed": 0,
        "changed": 1,
    }


def test_build_atwiki_quality_report_ignores_previous_run_success(tmp_path):
    report = _build_fixture_report(
        tmp_path,
        index=[_ITEM_A, _ITEM_B],
        changed_index=[_ITEM_A, _ITEM_B],
        changed_meta={"candidate_count": 2},
        detail_fetch_state={
            "run_started_at": "2026-05-31T12:00:00Z",
            "items": {
                "https://example.test/a": {
                    "attempted_at": "2026-05-30T12:00:00Z",
                    "ok": True,
                    "http_status": 200,
                },
                "https://example.test/b": {
                    "attempted_at": "2026-05-31T12:00:00Z",
                    "ok": False,
                    "http_status": None,
                    "error": "timeout",
                },
            },
        },
        details_json=[],
        details_jsonl="",
        before=[],
        current=[],
    )
    assert report["detail_fetch"]["attempted_url_count"] == 2
    assert report["detail_fetch"]["successful_url_count"] == 0
    assert report["detail_fetch"]["failed_url_count"] == 2


def test_build_atwiki_quality_report_warns_on_large_full_update(tmp_path):
    report = _build_fixture_report(
        tmp_path,
        index=[_ITEM_A],
        changed_index=[_ITEM_A],
        changed_meta={"candidate_count": 1, "fast_path": False},
        detail_fetch_state={
            "items": {"https://example.test/a": {"ok": True, "http_status": 200}}
        },
        details_json=[{"MS名": "A_LV1"}],
        details_jsonl='{"MS名":"A_LV1"}\n',
        before=[{"MS名": "A_LV1", "HP": 100}],
        current=[{"MS名": "A_LV1", "HP": 120}],
        report_kwargs={"full_update": True, "full_diff_warning_count": 1},
    )
    assert report["index"]["full_update"] is True
    assert {warning["id"] for warning in report["warnings"]} == {
        "large_full_update_diff"
    }


def test_build_atwiki_quality_report_embeds_fetch_stats(tmp_path):
    report = _build_fixture_report(
        tmp_path,
        report_date="20260611",
        index=[_ITEM_A],
        changed_index=[],
        changed_meta={
            "candidate_count": 0,
            "mode": "revalidate",
            "fallback_reason": "revalidate",
        },
        detail_fetch_state={"items": {}},
        details_json=[],
        details_jsonl="",
        fetch_stats={
            "phases": {
                "index": {"network_requests": 1, "status_200": 1, "body_bytes": 100},
                "details": {"network_requests": 5, "status_200": 5, "body_bytes": 500},
            },
            "totals": {
                "network_requests": 6,
                "status_200": 6,
                "body_bytes": 600,
                "duration_seconds": 12.5,
            },
        },
    )
    assert report["index"]["mode"] == "revalidate"
    assert report["fetch"]["totals"]["network_requests"] == 6
    assert report["fetch"]["totals"]["body_bytes"] == 600
    assert set(report["fetch"]["phases"]) == {"index", "details"}


def test_build_atwiki_quality_report_handles_missing_fetch_stats(tmp_path):
    report = _build_fixture_report(
        tmp_path, report_date="20260611", index=[], fetch_stats=None
    )
    assert report["fetch"] == {"totals": {}, "phases": {}}


@pytest.mark.parametrize(
    ("mode", "expected_ids"),
    [("revalidate", ["large_full_update_diff"]), ("fast", [])],
    ids=["revalidate_warns", "fast_does_not_warn"],
)
def test_large_diff_warning_depends_on_mode(mode, expected_ids):
    report = {
        "index": {"full_update": False, "mode": mode},
        "detail_fetch": {"attempted_url_count": 0, "failed_url_count": 0},
        "details": {"jsonl_records": 0},
        "msdata_diff": {"added": 150, "removed": 0, "changed": 100},
    }
    warnings = evaluate_quality_warnings(
        report,
        max_failure_rate=0.10,
        min_detail_record_ratio=0.80,
        full_diff_warning_count=200,
    )
    assert [w["id"] for w in warnings] == expected_ids


def test_repeated_parse_failures_only_include_current_candidates(
    tmp_path: Path,
) -> None:
    now = "2026-12-17T00:00:00Z"
    failed = {
        "name": "ファントムガンダム",
        "attempted_at": now,
        "ok": True,
        "http_status": 200,
        "parse_status": "failed",
        "repeated_parse_failure": True,
    }
    items = {
        "a": failed,
        "b": {**failed, "name": "初回", "repeated_parse_failure": False},
        "c": {**failed, "name": "前回のみ", "attempted_at": "2026-12-16T00:00:00Z"},
        "d": {**failed, "name": "候補外"},
        "e": {
            "name": "解析例外の機体",
            "attempted_at": now,
            "ok": False,
            "http_status": 200,
            "failure_stage": "parse_failed",
            "repeated_parse_failure": True,
        },
    }
    rc, report, _, _ = _run_report_cli(
        tmp_path,
        report_date="20261217",
        changed_index=[{"url": u} for u in "abce"],
        changed_meta={"candidate_count": 4},
        detail_fetch_state={"run_started_at": now, "items": items},
        out=tmp_path / "quality.json",
    )
    assert rc == 0
    detail = report["detail_fetch"]
    assert detail["repeated_parse_failures"] == ["ファントムガンダム", "解析例外の機体"]
    assert detail["successful_url_count"] == 2
    assert detail["failed_url_count"] == 2
    assert detail["parse_exception_count"] == 1
    assert "repeated_parse_failure" in {w["id"] for w in report["warnings"]}


def test_main_writes_report_github_output_and_step_summary(tmp_path, capsys):
    rc, report, gh_text, summary_text = _run_report_cli(
        tmp_path,
        out=tmp_path / "out/report.json",
        with_gh_output=True,
        with_summary=True,
    )
    assert rc == 0
    assert report["detail_fetch"]["attempted_url_count"] >= 0
    output_lines = gh_text.splitlines()
    assert f"warning_count={len(report['warnings'])}" in output_lines
    assert any(line.startswith("warning_summary=") for line in output_lines)
    assert "### atwiki 取得品質" in summary_text
    assert f"- warnings: {len(report['warnings'])}" in summary_text
    assert "msdata_diff:" in summary_text
    assert "atwiki quality report:" in capsys.readouterr().out


def test_main_step_summary_includes_fetch_totals_and_warnings(tmp_path):
    _, _, _, summary_text = _run_report_cli(
        tmp_path,
        fetch_stats={
            "phases": {},
            "totals": {
                "network_requests": 3,
                "status_200": 2,
                "status_304": 1,
                "failures": 0,
                "body_bytes": 10,
                "duration_seconds": 1.5,
            },
        },
        with_summary=True,
        extra_args=["--full-diff-warning-count", "0", "--full-update"],
    )
    assert "- fetch: requests=" in summary_text
    assert "- warning[" in summary_text


def test_main_survives_broken_fetch_stats_totals_and_phases(tmp_path):
    """fetch_stats.json の totals / phases が dict でなくても落ちない。"""
    rc, report, _, summary_text = _run_report_cli(
        tmp_path,
        fetch_stats={"phases": None, "totals": [1, 2]},
        with_summary=True,
    )
    assert rc == 0
    assert report["fetch"] == {"totals": {}, "phases": {}}
    assert "- fetch:" not in summary_text


@pytest.mark.parametrize(
    "broken",
    [None, "abc", [], {}, float("inf")],
    ids=["none", "non_numeric_str", "list", "dict", "infinity"],
)
def test_build_report_falls_back_on_unreadable_candidate_count(tmp_path, broken):
    """candidate_count が整数として読めないときは候補 URL 数で代替する。"""
    report = _build_fixture_report(
        tmp_path,
        report_date="20260611",
        index=[_ITEM_A],
        changed_index=[_ITEM_A],
        changed_meta={"candidate_count": broken},
        report_kwargs={"overrides_dir": tmp_path / "no_overrides"},
    )
    assert report["index"]["candidate_count"] == 1
    assert report["detail_fetch"]["attempted_url_count"] == 1


def test_build_report_keeps_readable_candidate_count(tmp_path):
    """整数として読める candidate_count（数字文字列を含む）は従来どおり使う。"""
    report = _build_fixture_report(
        tmp_path,
        report_date="20260611",
        index=[],
        changed_meta={"candidate_count": "3"},
        report_kwargs={"overrides_dir": tmp_path / "no_overrides"},
    )
    assert report["index"]["candidate_count"] == 3
    assert report["detail_fetch"]["attempted_url_count"] == 3
