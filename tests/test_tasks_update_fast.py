import json
import tarfile
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

import ms_data.tasks as tasks
from ms_data.core import task_runner
from ms_data.pipeline import generate_provenance, update_fast
from ms_data.scraping.change_detection import can_use_changed_only
from ms_data.scraping.defaults import INDEX_URL

from helpers import read_json, write_json

_EXPECTED_INDEX_CALL = (
    update_fast.SCRAPE_MODULE,
    ("index", "--url", INDEX_URL, "--out", "cache/index.json", "--ttl", "1h"),
)
_EXPECTED_DETECT_CHANGED_CALL = (
    update_fast.SCRAPE_MODULE,
    (
        "detect-changed",
        "--in", "cache/index.json",
        "--out", "cache/index_changed.json",
        "--meta-out", "cache/index_changed_meta.json",
        "--reports-dir", "reports",
        "--msdata", "msData.json",
        "--freshness-window", "1h",
        "--detail-fetch-state", "cache/detail_fetch_state.json",
        "--overrides-dir", "data/official_overrides",
        "--stale-detail-days", "14",
        "--min-age-coverage", "0.95",
    ),
)  # fmt: skip


def _install_fake_scrape(
    monkeypatch,
    tmp_path: Path,
    *,
    candidates: list[dict[str, Any]] | None = None,
    fast_path: bool = True,
    raw_meta: str | None = None,
    details_text: str | None = '{"MS名":"A_LV1"}\n',
    fail_step: str | None = None,
    fail_rc: int = 0,
    stub_followup: bool = False,
) -> list[tuple[str, tuple[str, ...]]]:
    monkeypatch.chdir(tmp_path)
    calls: list[tuple[str, tuple[str, ...]]] = []

    def fake_run(module: str, *args: str) -> int:
        calls.append((module, args))
        sub = args[0]
        if module == update_fast.SCRAPE_MODULE and sub == "detect-changed":
            if raw_meta is not None:
                path = tmp_path / "cache/index_changed_meta.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(raw_meta, encoding="utf-8")
            elif fail_step != "detect-changed" and candidates is not None:
                write_json(tmp_path / "cache/index_changed.json", candidates)
                write_json(
                    tmp_path / "cache/index_changed_meta.json",
                    {
                        "candidate_count": len(candidates),
                        "total_count": 558,
                        "fast_path": fast_path,
                        "fallback_reason": "",
                    },
                )
        elif (
            module == update_fast.SCRAPE_MODULE
            and sub == "details"
            and details_text is not None
        ):
            details = tmp_path / "cache/details.jsonl"
            details.parent.mkdir(parents=True, exist_ok=True)
            details.write_text(details_text, encoding="utf-8")
        return fail_rc if sub == fail_step else 0

    monkeypatch.setattr(task_runner, "run_python_module", fake_run)
    if stub_followup:
        monkeypatch.setattr(update_fast, "import_details", lambda: 0)
        monkeypatch.setattr(update_fast, "validate_strict", lambda: 0)
    return calls


def test_task_update_fast_skips_followup_steps_when_no_candidates(
    monkeypatch, tmp_path: Path
):
    monkeypatch.delenv("NO_NET", raising=False)
    calls = _install_fake_scrape(
        monkeypatch, tmp_path, candidates=[], details_text=None
    )

    assert update_fast.run_update_fast() == 0
    assert calls == [_EXPECTED_INDEX_CALL, _EXPECTED_DETECT_CHANGED_CALL]


def test_task_update_fast_runs_import_and_validate_when_candidates_exist(
    monkeypatch, tmp_path: Path
):
    monkeypatch.delenv("NO_NET", raising=False)
    calls = _install_fake_scrape(
        monkeypatch,
        tmp_path,
        candidates=[
            {"name": "A", "change_reasons": ["recent_update"]},
            {"name": "B", "change_reasons": ["recent_update"]},
        ],
    )
    import_mock = Mock(return_value=0)
    validate_mock = Mock(return_value=0)
    monkeypatch.setattr(update_fast, "import_details", import_mock)
    monkeypatch.setattr(update_fast, "validate_strict", validate_mock)

    assert update_fast.run_update_fast() == 0
    assert import_mock.call_count == 1
    assert validate_mock.call_count == 1
    assert calls == [
        _EXPECTED_INDEX_CALL,
        _EXPECTED_DETECT_CHANGED_CALL,
        (
            update_fast.SCRAPE_MODULE,
            (
                "details",
                "--in", "cache/index_changed.json",
                "--out", "cache/details.jsonl",
                "--rate", "2.0",
                "--limit", "0",
                "--ttl", "0s",
                "--detail-fetch-state-out", "cache/detail_fetch_state.json",
                "--overrides-dir", "data/official_overrides",
                "--changed-only",
            ),
        ),
    ]  # fmt: skip


def test_task_update_fast_disables_changed_only_for_index_reasoned_candidates(
    monkeypatch, tmp_path: Path
):
    calls = _install_fake_scrape(
        monkeypatch,
        tmp_path,
        candidates=[
            {"name": "New Candidate", "change_reasons": ["new_name", "recent_update"]}
        ],
        stub_followup=True,
    )

    assert update_fast.run_update_fast() == 0
    detail_call = calls[-1]
    assert detail_call[0] == update_fast.SCRAPE_MODULE
    assert detail_call[1][0] == "details"
    assert "--changed-only" not in detail_call[1]


def test_can_use_changed_only_rejects_stale_detail_cache_reason():
    changed_index = [
        {"name": "A", "change_reasons": ["recent_update", "stale_detail_cache"]}
    ]
    assert can_use_changed_only(changed_index, {"fast_path": True}) is False


def test_task_update_fast_disables_changed_only_in_no_network(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setenv("NO_NET", "1")
    calls = _install_fake_scrape(
        monkeypatch,
        tmp_path,
        candidates=[{"name": "A", "change_reasons": ["recent_update"]}],
        stub_followup=True,
    )

    assert update_fast.run_update_fast() == 0
    detail_call = calls[-1]
    assert detail_call[0] == update_fast.SCRAPE_MODULE
    assert detail_call[1][0] == "details"
    assert "--no-network" in detail_call[1]
    assert "--changed-only" not in detail_call[1]
    assert detail_call[1][detail_call[1].index("--ttl") + 1] == "1h"


def test_task_update_fast_fails_when_detect_changed_outputs_are_invalid(
    monkeypatch, tmp_path: Path
):
    _install_fake_scrape(monkeypatch, tmp_path, raw_meta="{invalid", details_text=None)
    assert update_fast.run_update_fast() == 1


@pytest.mark.parametrize(
    ("revalidate_env", "expect_flag"),
    [("1", True), (None, False)],
    ids=["enabled", "default_omitted"],
)
def test_task_detect_changed_revalidate_flag(
    monkeypatch, tmp_path: Path, revalidate_env, expect_flag
):
    if revalidate_env is None:
        monkeypatch.delenv("REVALIDATE", raising=False)
    else:
        monkeypatch.setenv("REVALIDATE", revalidate_env)
    calls = _install_fake_scrape(monkeypatch, tmp_path, details_text=None)

    assert update_fast.run_detect_changed() == 0
    assert calls[0][0] == update_fast.SCRAPE_MODULE
    assert ("--revalidate" in calls[0][1]) is expect_flag
    assert "--force-full" not in calls[0][1]


def test_empty_fetch_preserves_snapshot_inputs_without_import(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("REPORT_DATE", "20260930")
    monkeypatch.setenv("RAW_SNAPSHOT_FILE", "snapshot.tar.xz")

    write_json(Path("msData.json"), [{"MS名": "保持_LV1", "HP": 10000}])
    before = Path("msData.json").read_bytes()
    diff = Path("reports/2026/09/diff_msdata_20260930.md")
    diff.parent.mkdir(parents=True)
    diff.write_text("差分なし\n", encoding="utf-8")

    def fake_run(module, *args):
        if module != update_fast.SCRAPE_MODULE:
            assert module == "ms_data.pipeline.generate_provenance"
            return generate_provenance.main(list(args))
        if args[0] == "index":
            write_json(
                Path("cache/index.json"),
                [{"name": "対象", "url": "https://example.test/1"}],
            )
            Path("cache/html").mkdir(exist_ok=True)
        elif args[0] == "detect-changed":
            write_json(
                Path("cache/index_changed.json"),
                [{"name": "対象", "change_reasons": ["official_override_due"]}],
            )
            write_json(
                Path("cache/index_changed_meta.json"),
                {"candidate_count": 1, "fast_path": True},
            )
        elif args[0] == "details":
            Path("cache/details.jsonl").write_text("", encoding="utf-8")
            write_json(
                Path("cache/detail_fetch_state.json"),
                {"items": {"https://example.test/1": {"ok": False}}},
            )
        return 0

    monkeypatch.setattr(task_runner, "run_python_module", fake_run)
    monkeypatch.setattr(
        update_fast,
        "import_details",
        lambda: (_ for _ in ()).throw(AssertionError("must not import")),
    )
    # 初回（JSONなし）と、前回のJSONが残る場合の双方で今回の空結果を保存する。
    for old in (None, [{"MS名": "古い証拠_LV1"}]):
        if old is not None:
            write_json(Path("cache/details.json"), old)
        assert update_fast.run_update_fast() == 0
        assert read_json(Path("cache/details.json")) == []
        assert Path("msData.json").read_bytes() == before
        assert tasks.task_snapshot() == 0
        with tarfile.open("snapshot.tar.xz") as archive:
            assert json.load(archive.extractfile("cache/details.json")) == []
            assert archive.extractfile("cache/details.jsonl").read() == b""
            assert "cache/detail_fetch_state.json" in archive.getnames()


@pytest.mark.parametrize(
    ("failing_step", "expected_rc", "expected_calls"),
    [
        ("index", 3, ["index"]),
        ("detect-changed", 4, ["index", "detect-changed"]),
        ("details", 5, ["index", "detect-changed", "details"]),
    ],
    ids=["index_fails", "detect_changed_fails", "details_fails"],
)
def test_update_fast_stops_on_step_failure(
    monkeypatch, tmp_path: Path, failing_step: str, expected_rc: int, expected_calls
):
    monkeypatch.delenv("NO_NET", raising=False)
    calls = _install_fake_scrape(
        monkeypatch,
        tmp_path,
        candidates=[{"name": "A", "change_reasons": ["recent_update"]}],
        details_text=None,
        fail_step=failing_step,
        fail_rc=expected_rc,
    )

    assert tasks.main(["update-fast"]) == expected_rc
    assert all(module == update_fast.SCRAPE_MODULE for module, _ in calls)
    assert [args[0] for _, args in calls] == expected_calls


def test_update_fast_passes_force_full_and_propagates_import_or_validate_error(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setenv("FORCE_FULL", "1")
    calls = _install_fake_scrape(
        monkeypatch,
        tmp_path,
        candidates=[{"name": "A", "change_reasons": ["force_full"]}],
        fast_path=False,
    )
    monkeypatch.setattr(update_fast, "import_details", lambda: 6)

    assert update_fast.run_update_fast() == 6
    detect_call = next(c for c in calls if c[1][0] == "detect-changed")
    assert "--force-full" in detect_call[1]
    details_call = next(c for c in calls if c[1][0] == "details")
    assert "--changed-only" not in details_call[1]

    monkeypatch.setattr(update_fast, "import_details", lambda: 0)
    monkeypatch.setattr(update_fast, "validate_strict", lambda: 7)
    assert update_fast.run_update_fast() == 7


def test_require_env_raises_when_missing(monkeypatch):
    monkeypatch.delenv("SNAPSHOT", raising=False)
    with pytest.raises(SystemExit, match="SNAPSHOT"):
        task_runner.require_env("SNAPSHOT")
    monkeypatch.setenv("SNAPSHOT", "snap.tar.xz")
    assert task_runner.require_env("SNAPSHOT") == "snap.tar.xz"
