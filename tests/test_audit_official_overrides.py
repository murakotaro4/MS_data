import re
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from ms_data.audit import audit_official_overrides
from ms_data.gh.notify_override_due import DueCounts, should_comment
from ms_data.pipeline.override_review import load_lifecycle_metadata

from helpers import make_fetch_state, write_json, write_override_file

_HP_OVERRIDE = {
    "MS名": "ザクⅢ改_LV1",
    "values": {"HP": 27000},
    "stale_values": {"HP": 23500},
}


def _run_audit_cli(
    tmp_path: Path,
    *,
    overrides: list[dict[str, Any]],
    current: list[dict[str, Any]],
    file_fields: dict[str, Any] | None = None,
    today: str | None = None,
    extra_args: list[str] | None = None,
    with_gh_outputs: bool = False,
    **optional_files: Any,
) -> tuple[int, str, str, str]:
    overrides_dir = tmp_path / "official_overrides"
    write_override_file(overrides_dir, overrides, **(file_fields or {}))
    current_path = tmp_path / "current.json"
    out_path = tmp_path / "audit.md"
    write_json(current_path, current)

    argv = [
        "--overrides-dir", str(overrides_dir),
        "--current", str(current_path),
        "--out", str(out_path),
    ]  # fmt: skip
    flag_map = {
        "before": "--before",
        "raw": "--raw",
        "index": "--index",
        "state": "--detail-fetch-state",
        "meta": "--changed-meta",
    }
    for key, data in optional_files.items():
        if data is not None:
            path = tmp_path / f"{key}.json"
            write_json(path, data)
            argv.extend([flag_map[key], str(path)])
    if today is not None:
        argv.extend(["--today", today])
    gh_output = tmp_path / "github_output.txt"
    step_summary = tmp_path / "summary.md"
    if with_gh_outputs:
        argv.extend(
            ["--github-output", str(gh_output), "--step-summary", str(step_summary)]
        )
    argv.extend(extra_args or [])

    rc = audit_official_overrides.main(argv)
    return (
        rc,
        out_path.read_text(encoding="utf-8"),
        gh_output.read_text(encoding="utf-8") if with_gh_outputs else "",
        step_summary.read_text(encoding="utf-8") if with_gh_outputs else "",
    )


def test_audit_reports_protected_and_upstream_current(tmp_path):
    url = "https://example.test/1"
    rc, text, _, _ = _run_audit_cli(
        tmp_path,
        file_fields={"review_after": "2026-05-01", "remove_after": "2026-06-30"},
        overrides=[
            {
                "MS名": "ザクⅢ改_LV1",
                "values": {"HP": 27000, "スピード": 145},
                "stale_values": {"HP": 23500, "スピード": 140},
            }
        ],
        before=[{"MS名": "ザクⅢ改_LV1", "HP": 27000, "スピード": 145}],
        raw=[{"MS名": "ザクⅢ改_LV1", "HP": 23500, "スピード": 145}],
        current=[{"MS名": "ザクⅢ改_LV1", "HP": 27000, "スピード": 145}],
        index=[{"name": "ザクⅢ改", "url": url}],
        meta={"generated_at": "2026-05-31T00:00:00Z"},
        state=make_fetch_state(
            url,
            {"ザクⅢ改_LV1": {"HP": 23500, "スピード": 145}},
            run_at="2026-05-31T00:01:00Z",
            fetched_at="2026-05-31T00:01:01Z",
        ),
        today="2026-05-31",
        extra_args=["--fail-on-protected-rollback"],
    )
    assert rc == 0
    assert "- protected_by_override: 1" in text
    assert "- upstream_current: 1" in text
    assert "- review_due: 2" in text
    assert "ザクⅢ改_LV1" in text


def test_audit_treats_missing_raw_override_record_as_not_upstream_current(tmp_path):
    rc, text, _, _ = _run_audit_cli(
        tmp_path,
        overrides=[_HP_OVERRIDE],
        before=[{"MS名": "ザクⅢ改_LV1", "HP": 27000}],
        raw=[{"MS名": "別機体_LV1", "HP": 12500}],
        current=[{"MS名": "ザクⅢ改_LV1", "HP": 27000}],
    )
    assert rc == 0
    assert "- already_protected: 1" in text
    assert "- upstream_current:" not in text


@pytest.mark.parametrize(
    ("current_hp", "file_fields", "today", "flag", "expected_text"),
    [
        (23500, None, None, "--fail-on-protected-rollback", "protected_rollback"),
        (
            27000,
            {"remove_after": "2026-05-31"},
            "2026-05-31",
            "--fail-on-remove-due",
            "- remove_due: 1",
        ),
    ],
    ids=["protected_rollback", "remove_due"],
)
def test_audit_fails_on_enforced_condition(
    tmp_path, current_hp, file_fields, today, flag, expected_text
):
    rc, text, _, _ = _run_audit_cli(
        tmp_path,
        file_fields=file_fields,
        overrides=[_HP_OVERRIDE],
        current=[{"MS名": "ザクⅢ改_LV1", "HP": current_hp}],
        today=today,
        extra_args=[flag],
    )
    assert rc == 1
    assert expected_text in text


def test_audit_writes_github_output_and_step_summary(tmp_path):
    rc, _, output_text, summary_text = _run_audit_cli(
        tmp_path,
        file_fields={"review_after": "2026-05-01", "remove_after": "2026-06-30"},
        overrides=[_HP_OVERRIDE],
        current=[{"MS名": "ザクⅢ改_LV1", "HP": 27000}],
        today="2026-05-31",
        with_gh_outputs=True,
    )
    assert rc == 0
    assert "review_due=1" in output_text
    assert "remove_due=0" in output_text
    assert "due_count=1" in output_text
    assert re.search(r"^due_fingerprint=[0-9a-f]{64}$", output_text, re.MULTILINE)
    assert "### official_overrides 期限監査" in summary_text


def _due_rows():
    rows, _, _ = audit_official_overrides.build_audit(
        overrides={
            "ザクⅢ改_LV1": {
                "HP": {"value": 27000, "stale_value": 23500},
                "スピード": {"value": 145, "stale_value": 140},
            }
        },
        current_records={},
        raw_records={},
        before_records={},
        lifecycle_metadata={
            ("ザクⅢ改_LV1", field): {
                "file": "20260528.json",
                "review_after": "2026-05-01",
                "remove_after": "2026-06-30",
            }
            for field in ("HP", "スピード")
        },
        today=date(2026, 5, 31),
    )
    return rows


def test_due_fingerprint_ignores_row_order_and_daily_fetch_metadata():
    rows = _due_rows()
    next_day = [
        {
            **row,
            "attempted_at": "2026-06-01T00:00:00Z",
            "fetched_at": "2026-06-01T00:00:01Z",
            "before": 0,
            "raw": 1,
            "current": 2,
            "status": "upstream_current",
            "evidence_status": "match",
        }
        for row in reversed(rows)
    ]
    scheduled = {**rows[0], "MS名": "別機体_LV1", "lifecycle": "scheduled"}

    fingerprint = audit_official_overrides.build_due_fingerprint(rows)
    assert audit_official_overrides.build_due_fingerprint(next_day) == fingerprint
    assert (
        audit_official_overrides.build_due_fingerprint([*rows, scheduled])
        == fingerprint
    )


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("MS名", "別機体_LV1"),
        ("field", "スラスター"),
        ("lifecycle", "remove_due"),
        ("review_after", "2026-05-02"),
        ("remove_after", "2026-07-01"),
        ("expires_after", "2026-07-02"),
        ("override", 27500),
        ("stale", 24000),
        ("override_file", "20260601.json"),
    ],
)
def test_due_fingerprint_changes_when_same_count_targets_or_settings_change(key, value):
    rows = _due_rows()
    changed = [{**rows[0], key: value}, rows[1]]
    assert len(rows) == len(changed)
    assert audit_official_overrides.build_due_fingerprint(
        rows
    ) != audit_official_overrides.build_due_fingerprint(changed)


@pytest.mark.parametrize("scope", ["unset", "file", "entry"])
def test_expiry_change_notifies_but_unchanged_next_day_is_suppressed(tmp_path, scope):
    directory = tmp_path / "overrides"
    entry = {
        "MS名": "ガブスレイ_LV2",
        "values": {"中スロット": 22},
        "stale_values": {"中スロット": 12},
    }
    data = {
        "schema_version": "1",
        "review_after": "2026-10-12",
        "remove_after": "2026-10-19",
        "overrides": [entry],
    }
    if scope != "unset":
        data["expires_after"] = "2026-10-18"
    if scope == "entry":
        entry["expires_after"] = "2026-10-19"

    def audit(today):
        write_json(directory / "test.json", data)
        rows, _, lifecycle = audit_official_overrides.build_audit(
            overrides=audit_official_overrides.update_msdata.load_official_overrides(
                directory
            ),
            current_records={},
            raw_records={},
            before_records={},
            lifecycle_metadata=load_lifecycle_metadata(directory),
            today=today,
        )
        return rows, DueCounts(
            lifecycle["review_due"],
            lifecycle["remove_due"],
            audit_official_overrides.build_due_fingerprint(rows),
        )

    rows, previous = audit(date(2026, 10, 12))
    expected = {"unset": "", "file": "2026-10-18", "entry": "2026-10-19"}
    assert rows[0]["expires_after"] == expected[scope]
    _, next_day = audit(date(2026, 10, 13))
    assert not should_comment(previous, next_day)

    target = entry if scope == "entry" else data
    target["expires_after"] = "2026-10-20"
    rows, changed = audit(date(2026, 10, 13))
    assert rows[0]["expires_after"] == "2026-10-20"
    assert (previous.review_due, previous.remove_due) == (
        changed.review_due,
        changed.remove_due,
    )
    assert should_comment(previous, changed)
