import json
from pathlib import Path

import pytest

import ms_data.tasks as tasks
from ms_data.core import task_runner
from ms_data.pipeline import update_fast
from ms_data.scraping.change_detection import can_use_changed_only
from ms_data.scraping.defaults import INDEX_URL

from helpers import write_json


def test_task_update_fast_skips_followup_steps_when_no_candidates(
    monkeypatch, tmp_path: Path
):
    calls = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NO_NET", raising=False)

    def fake_run_python_module(module: str, *args: str) -> int:
        calls.append((module, args))
        if module == "ms_data.scraping.scrape_msdata" and args[0] == "detect-changed":
            write_json(tmp_path / "cache/index_changed.json", [])
            write_json(
                tmp_path / "cache/index_changed_meta.json",
                {
                    "candidate_count": 0,
                    "total_count": 558,
                    "fast_path": True,
                    "fallback_reason": "",
                },
            )
        return 0

    monkeypatch.setattr(task_runner, "run_python_module", fake_run_python_module)

    rc = update_fast.run_update_fast()

    assert rc == 0
    assert calls == [
        (
            "ms_data.scraping.scrape_msdata",
            (
                "index",
                "--url",
                INDEX_URL,
                "--out",
                "cache/index.json",
                "--ttl",
                "1h",
            ),
        ),
        (
            "ms_data.scraping.scrape_msdata",
            (
                "detect-changed",
                "--in",
                "cache/index.json",
                "--out",
                "cache/index_changed.json",
                "--meta-out",
                "cache/index_changed_meta.json",
                "--reports-dir",
                "reports",
                "--msdata",
                "msData.json",
                "--freshness-window",
                "1h",
                "--detail-fetch-state",
                "cache/detail_fetch_state.json",
                "--overrides-dir",
                "data/official_overrides",
                "--stale-detail-days",
                "14",
                "--min-age-coverage",
                "0.95",
            ),
        ),
    ]


def test_task_update_fast_runs_import_and_validate_when_candidates_exist(
    monkeypatch, tmp_path: Path
):
    calls = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NO_NET", raising=False)

    def fake_run_python_module(module: str, *args: str) -> int:
        calls.append((module, args))
        if module == "ms_data.scraping.scrape_msdata" and args[0] == "detect-changed":
            write_json(
                tmp_path / "cache/index_changed.json",
                [
                    {
                        "name": "A",
                        "change_reasons": ["recent_update"],
                    },
                    {
                        "name": "B",
                        "change_reasons": ["recent_update"],
                    },
                ],
            )
            write_json(
                tmp_path / "cache/index_changed_meta.json",
                {
                    "candidate_count": 2,
                    "total_count": 558,
                    "fast_path": True,
                    "fallback_reason": "",
                },
            )
        if module == "ms_data.scraping.scrape_msdata" and args[0] == "details":
            details = tmp_path / "cache/details.jsonl"
            details.parent.mkdir(parents=True, exist_ok=True)
            details.write_text('{"MS名":"A_LV1"}\n', encoding="utf-8")
        return 0

    import_called = {"value": False}
    validate_called = {"value": False}

    monkeypatch.setattr(task_runner, "run_python_module", fake_run_python_module)
    monkeypatch.setattr(
        update_fast,
        "import_details",
        lambda: import_called.__setitem__("value", True) or 0,
    )
    monkeypatch.setattr(
        update_fast,
        "validate_strict",
        lambda: validate_called.__setitem__("value", True) or 0,
    )

    rc = update_fast.run_update_fast()

    assert rc == 0
    assert import_called["value"] is True
    assert validate_called["value"] is True
    assert calls == [
        (
            "ms_data.scraping.scrape_msdata",
            (
                "index",
                "--url",
                INDEX_URL,
                "--out",
                "cache/index.json",
                "--ttl",
                "1h",
            ),
        ),
        (
            "ms_data.scraping.scrape_msdata",
            (
                "detect-changed",
                "--in",
                "cache/index.json",
                "--out",
                "cache/index_changed.json",
                "--meta-out",
                "cache/index_changed_meta.json",
                "--reports-dir",
                "reports",
                "--msdata",
                "msData.json",
                "--freshness-window",
                "1h",
                "--detail-fetch-state",
                "cache/detail_fetch_state.json",
                "--overrides-dir",
                "data/official_overrides",
                "--stale-detail-days",
                "14",
                "--min-age-coverage",
                "0.95",
            ),
        ),
        (
            "ms_data.scraping.scrape_msdata",
            (
                "details",
                "--in",
                "cache/index_changed.json",
                "--out",
                "cache/details.jsonl",
                "--rate",
                "2.0",
                "--limit",
                "0",
                "--ttl",
                "0s",
                "--detail-fetch-state-out",
                "cache/detail_fetch_state.json",
                "--overrides-dir",
                "data/official_overrides",
                "--changed-only",
            ),
        ),
    ]


def test_task_update_fast_disables_changed_only_for_index_reasoned_candidates(
    monkeypatch, tmp_path: Path
):
    calls = []
    monkeypatch.chdir(tmp_path)

    def fake_run_python_module(module: str, *args: str) -> int:
        calls.append((module, args))
        if module == "ms_data.scraping.scrape_msdata" and args[0] == "detect-changed":
            write_json(
                tmp_path / "cache/index_changed.json",
                [
                    {
                        "name": "New Candidate",
                        "change_reasons": ["new_name", "recent_update"],
                    }
                ],
            )
            write_json(
                tmp_path / "cache/index_changed_meta.json",
                {
                    "candidate_count": 1,
                    "total_count": 558,
                    "fast_path": True,
                    "fallback_reason": "",
                },
            )
        if module == "ms_data.scraping.scrape_msdata" and args[0] == "details":
            details = tmp_path / "cache/details.jsonl"
            details.parent.mkdir(parents=True, exist_ok=True)
            details.write_text('{"MS名":"A_LV1"}\n', encoding="utf-8")
        return 0

    monkeypatch.setattr(task_runner, "run_python_module", fake_run_python_module)
    monkeypatch.setattr(update_fast, "import_details", lambda: 0)
    monkeypatch.setattr(update_fast, "validate_strict", lambda: 0)

    rc = update_fast.run_update_fast()

    assert rc == 0
    detail_call = calls[-1]
    assert detail_call[0] == "ms_data.scraping.scrape_msdata"
    assert detail_call[1][0] == "details"
    assert "--changed-only" not in detail_call[1]


def test_can_use_changed_only_rejects_stale_detail_cache_reason():
    changed_index = [
        {
            "name": "A",
            "change_reasons": ["recent_update", "stale_detail_cache"],
        }
    ]
    meta = {"fast_path": True}

    assert can_use_changed_only(changed_index, meta) is False


def test_task_update_fast_disables_changed_only_in_no_network(
    monkeypatch, tmp_path: Path
):
    calls = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NO_NET", "1")

    def fake_run_python_module(module: str, *args: str) -> int:
        calls.append((module, args))
        if module == "ms_data.scraping.scrape_msdata" and args[0] == "detect-changed":
            write_json(
                tmp_path / "cache/index_changed.json",
                [{"name": "A", "change_reasons": ["recent_update"]}],
            )
            write_json(
                tmp_path / "cache/index_changed_meta.json",
                {
                    "candidate_count": 1,
                    "total_count": 558,
                    "fast_path": True,
                    "fallback_reason": "",
                },
            )
        if module == "ms_data.scraping.scrape_msdata" and args[0] == "details":
            details = tmp_path / "cache/details.jsonl"
            details.parent.mkdir(parents=True, exist_ok=True)
            details.write_text('{"MS名":"A_LV1"}\n', encoding="utf-8")
        return 0

    monkeypatch.setattr(task_runner, "run_python_module", fake_run_python_module)
    monkeypatch.setattr(update_fast, "import_details", lambda: 0)
    monkeypatch.setattr(update_fast, "validate_strict", lambda: 0)

    rc = update_fast.run_update_fast()

    assert rc == 0
    detail_call = calls[-1]
    assert detail_call[0] == "ms_data.scraping.scrape_msdata"
    assert detail_call[1][0] == "details"
    assert "--no-network" in detail_call[1]
    assert "--changed-only" not in detail_call[1]
    assert detail_call[1][detail_call[1].index("--ttl") + 1] == "1h"


def test_task_update_fast_fails_when_detect_changed_outputs_are_invalid(
    monkeypatch, tmp_path: Path
):
    monkeypatch.chdir(tmp_path)

    def fake_run_python_module(module: str, *args: str) -> int:
        if module == "ms_data.scraping.scrape_msdata" and args[0] == "detect-changed":
            path = tmp_path / "cache/index_changed_meta.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{invalid", encoding="utf-8")
        return 0

    monkeypatch.setattr(task_runner, "run_python_module", fake_run_python_module)

    rc = update_fast.run_update_fast()

    assert rc == 1


def test_task_detect_changed_passes_revalidate_flag(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("REVALIDATE", "1")
    calls = []

    def fake_run_python_module(module: str, *args: str) -> int:
        calls.append((module, args))
        return 0

    monkeypatch.setattr(task_runner, "run_python_module", fake_run_python_module)

    rc = update_fast.run_detect_changed()

    assert rc == 0
    assert calls[0][0] == "ms_data.scraping.scrape_msdata"
    assert "--revalidate" in calls[0][1]
    assert "--force-full" not in calls[0][1]


def test_task_detect_changed_omits_revalidate_flag_by_default(
    monkeypatch, tmp_path: Path
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("REVALIDATE", raising=False)
    calls = []

    def fake_run_python_module(module: str, *args: str) -> int:
        calls.append((module, args))
        return 0

    monkeypatch.setattr(task_runner, "run_python_module", fake_run_python_module)

    rc = update_fast.run_detect_changed()

    assert rc == 0
    assert "--revalidate" not in calls[0][1]


def test_empty_fetch_preserves_snapshot_inputs_without_import(monkeypatch, tmp_path):
    import tarfile

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("REPORT_DATE", "20260930")
    monkeypatch.setenv("RAW_SNAPSHOT_FILE", "snapshot.tar.xz")
    from ms_data.pipeline import generate_provenance

    write_json(Path("msData.json"), [{"MS名": "保持_LV1", "HP": 10000}])
    before = Path("msData.json").read_bytes()
    diff = Path("reports/2026/09/diff_msdata_20260930.md")
    diff.parent.mkdir(parents=True)
    diff.write_text("差分なし\n", encoding="utf-8")

    def fake_run(module, *args):
        if module != "ms_data.scraping.scrape_msdata":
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
        assert json.loads(Path("cache/details.json").read_text(encoding="utf-8")) == []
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
)
def test_update_fast_stops_on_step_failure(
    monkeypatch, tmp_path: Path, failing_step: str, expected_rc: int, expected_calls
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NO_NET", raising=False)
    seen: list[str] = []

    def fake_run(module: str, *args: str) -> int:
        assert module == update_fast.SCRAPE_MODULE
        sub = args[0]
        seen.append(sub)
        if sub == "detect-changed" and failing_step != "detect-changed":
            write_json(
                tmp_path / "cache/index_changed.json",
                [{"name": "A", "change_reasons": ["recent_update"]}],
            )
            write_json(
                tmp_path / "cache/index_changed_meta.json",
                {"candidate_count": 1, "fast_path": True},
            )
        return expected_rc if sub == failing_step else 0

    monkeypatch.setattr(task_runner, "run_python_module", fake_run)

    assert tasks.main(["update-fast"]) == expected_rc
    assert seen == expected_calls


def test_update_fast_passes_force_full_and_propagates_import_or_validate_error(
    monkeypatch, tmp_path: Path
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FORCE_FULL", "1")
    calls: list[tuple[str, tuple[str, ...]]] = []

    def fake_run(module: str, *args: str) -> int:
        calls.append((module, args))
        if module == update_fast.SCRAPE_MODULE and args[0] == "detect-changed":
            write_json(
                tmp_path / "cache/index_changed.json",
                [{"name": "A", "change_reasons": ["force_full"]}],
            )
            write_json(
                tmp_path / "cache/index_changed_meta.json",
                {"candidate_count": 1, "fast_path": False},
            )
        elif module == update_fast.SCRAPE_MODULE and args[0] == "details":
            details = tmp_path / "cache/details.jsonl"
            details.parent.mkdir(parents=True, exist_ok=True)
            details.write_text('{"MS名": "A_LV1"}\n', encoding="utf-8")
        return 0

    monkeypatch.setattr(task_runner, "run_python_module", fake_run)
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
