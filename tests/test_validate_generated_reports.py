from pathlib import Path

from ms_data.validation import validate_generated_reports

from helpers import write_json


def test_validate_generated_reports_accepts_current_report_shapes(tmp_path: Path):
    reports = tmp_path / "reports"
    schema_dir = Path("schema/reports")
    write_json(
        reports / "atwiki_quality_20260531.json",
        {
            "schema_version": "1",
            "report_date": "20260531",
            "source_run_id": "1",
            "index": {
                "total_count": 1,
                "candidate_count": 1,
                "full_update": False,
                "fast_path": True,
                "fallback_reason": "none",
            },
            "detail_fetch": {
                "attempted_url_count": 1,
                "successful_url_count": 1,
                "failed_url_count": 0,
                "http_status_counts": {"200": 1},
                "conditional_cache_hit_count": 0,
                "cache_utilization": 0.0,
            },
            "details": {"json_records": 1, "jsonl_records": 1},
            "msdata_diff": {
                "old_count": 1,
                "new_count": 1,
                "added": 0,
                "removed": 0,
                "changed": 0,
            },
            "warnings": [],
        },
    )
    write_json(
        reports / "auto_review_20260531.json",
        {
            "schema_version": "1",
            "generated_at": "2026-05-31T10:00:00Z",
            "report_date": "20260531",
            "source_run_id": "1",
            "pr_number": "97",
            "head_ref": "data/auto-update-20260531",
            "head_sha": "abc",
            "status": "stopped",
            "stop_reason": "no_response",
            "merge_ok": False,
            "merged": False,
            "findings": 0,
            "review_complete": False,
            "review": {
                "responded": False,
                "attempts_used": 3,
                "max_attempts": 3,
                "attempt_timeout_seconds": 420,
                "trigger_comment_ids": [],
                "first_trigger_created_at": "2026-05-31T09:10:00Z",
            },
        },
    )
    (reports / "rollback_guard_20260531.md").write_text(
        "\n".join(
            [
                "# msData 巻き戻りガード",
                "- protected_rollback: 0",
                "- numeric_decrease: 0",
                "- mixed_level_change: 0",
            ]
        ),
        encoding="utf-8",
    )
    (reports / "official_overrides_audit_20260531.md").write_text(
        "\n".join(
            [
                "# official_overrides 監査",
                "- review_due: 0",
                "- remove_due: 0",
                "## 期限確認",
            ]
        ),
        encoding="utf-8",
    )
    (reports / "field_completeness_20260531.md").write_text(
        "\n".join(
            [
                "# フィールド充足率監査",
                "## サマリ",
                "- missing_key: 0",
                "- empty_value: 0",
                "- pair_missing: 0",
                "- suppressed: 0",
                "- expired: 0",
                "## missing_key",
                "## empty_value",
                "## pair_missing",
                "## suppressed",
                "## expired",
            ]
        ),
        encoding="utf-8",
    )

    assert validate_generated_reports.validate_reports(reports, schema_dir) == []


def test_validate_generated_reports_rejects_missing_required_json_field(
    tmp_path: Path,
):
    reports = tmp_path / "reports"
    schema_dir = Path("schema/reports")
    write_json(
        reports / "atwiki_quality_20260531.json",
        {
            "schema_version": "1",
            "report_date": "20260531",
        },
    )

    messages = validate_generated_reports.validate_reports(reports, schema_dir)

    assert any("source_run_id" in message for message in messages)


def test_validate_generated_reports_rejects_incomplete_field_completeness_report(
    tmp_path: Path,
):
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "field_completeness_20260531.md").write_text(
        "# フィールド充足率監査\n## サマリ\n- missing_key: 0\n",
        encoding="utf-8",
    )

    messages = validate_generated_reports.validate_reports(
        reports, Path("schema/reports")
    )

    assert any("- empty_value:" in message for message in messages)
    assert any("## expired" in message for message in messages)


def test_validate_reports_returns_empty_when_reports_dir_missing(tmp_path: Path):
    assert (
        validate_generated_reports.validate_reports(
            tmp_path / "none", Path("schema/reports")
        )
        == []
    )


def test_validate_reports_reports_missing_schema(tmp_path: Path):
    reports = tmp_path / "reports"
    reports.mkdir()

    messages = validate_generated_reports.validate_reports(reports, tmp_path / "s")

    assert any(message.startswith("schema not found:") for message in messages)


def test_validate_reports_reports_invalid_json(tmp_path: Path):
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "atwiki_quality_20260531.json").write_text("{bad", encoding="utf-8")

    messages = validate_generated_reports.validate_reports(
        reports, Path("schema/reports")
    )

    assert any("JSON validation failed" in message for message in messages)


def test_validate_reports_rejects_incomplete_source_reports(tmp_path: Path):
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "source_excerpt_20260531.md").write_text(
        "# 取得元抜粋\n", encoding="utf-8"
    )
    (reports / "source_slot_audit_20260531.md").write_text(
        "# 取得元スロット監査\n", encoding="utf-8"
    )

    messages = validate_generated_reports.validate_reports(
        reports, Path("schema/reports")
    )

    assert any("- excerpt_rows:" in message for message in messages)
    assert any("- held_record_count:" in message for message in messages)


def test_main_returns_exit_code_by_result(tmp_path: Path, capsys):
    reports = tmp_path / "reports"
    reports.mkdir()
    args = ["--reports-dir", str(reports), "--schema-dir", "schema/reports"]
    assert validate_generated_reports.main(args) == 0
    assert "OK:" in capsys.readouterr().out

    (reports / "rollback_guard_20260531.md").write_text("x", encoding="utf-8")
    assert validate_generated_reports.main(args) == 1
    assert "ERROR:" in capsys.readouterr().err
