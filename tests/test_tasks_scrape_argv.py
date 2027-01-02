"""tasks.py の scrape 系 argv 組み立てと CI ターゲット表の契約テスト。"""

from __future__ import annotations

from pathlib import Path

import pytest

import ms_data.tasks as tasks
from ms_data.core import task_runner
from ms_data.pipeline import update_fast
from ms_data.scraping import defaults as scrape_defaults


@pytest.fixture
def capture(monkeypatch):
    calls: list[tuple[str, tuple[str, ...]]] = []

    def fake_run_python_module(module: str, *args: str) -> int:
        calls.append((module, args))
        return 0

    monkeypatch.setattr(task_runner, "run_python_module", fake_run_python_module)
    for name in (
        "NO_NET",
        "FORCE",
        "CHANGED_ONLY",
        "RATE",
        "LIMIT",
        "TTL",
        "OFFICIAL_OVERRIDES_DIR",
    ):
        monkeypatch.delenv(name, raising=False)
    return calls


def test_scrape_index_argv_order(capture):
    assert tasks.task_scrape_index() == 0
    assert capture == [
        (
            update_fast.SCRAPE_MODULE,
            (
                "index",
                "--url",
                scrape_defaults.INDEX_URL,
                "--out",
                "cache/index.json",
                "--ttl",
                tasks.DEFAULT_TTL,
            ),
        )
    ]


def test_scrape_details_argv_order_with_flags(capture, monkeypatch):
    monkeypatch.setenv("CHANGED_ONLY", "1")
    monkeypatch.setenv("NO_NET", "1")
    monkeypatch.setenv("FORCE", "1")
    monkeypatch.setenv("RATE", "1.5")
    monkeypatch.setenv("LIMIT", "3")

    assert tasks.task_scrape_details() == 0
    assert capture[0][1] == (
        "details",
        "--in",
        "cache/index.json",
        "--out",
        "cache/details.jsonl",
        "--rate",
        "1.5",
        "--limit",
        "3",
        "--ttl",
        tasks.DEFAULT_TTL,
        "--detail-fetch-state-out",
        "cache/detail_fetch_state.json",
        "--overrides-dir",
        "data/official_overrides",
        "--no-network",
        "--force",
        "--changed-only",
    )


def test_labels_argv_order(capture):
    assert tasks.task_labels() == 0
    assert capture[0][1] == (
        "labels",
        "--in",
        "cache/index.json",
        "--out",
        "cache/labels_raw.jsonl",
        "--rate",
        str(tasks.DEFAULT_RATE),
        "--limit",
        "0",
        "--ttl",
        tasks.DEFAULT_TTL,
    )


def test_ci_targets_are_registered_tasks():
    assert tasks.CI_TARGETS
    for name in tasks.CI_TARGETS:
        assert name in tasks.TASKS
    assert "format-check" in tasks.CI_TARGETS
    assert tasks.CI_TARGETS[-1] == "validate-strict"


def test_format_check_invokes_black_and_hints_fix_on_failure(
    capture, monkeypatch, capsys
):
    assert tasks.task_format_check() == 0
    assert capture == [("black", ("--check", "."))]
    assert capsys.readouterr().err == ""

    monkeypatch.setattr(task_runner, "run_python_module", lambda *_args: 1)
    assert tasks.task_format_check() == 1
    assert "ms_data.tasks format" in capsys.readouterr().err


def test_load_detect_changed_outputs_reports_invalid_shape(
    monkeypatch, tmp_path: Path, capsys
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache/index_changed.json").write_text("{}", encoding="utf-8")
    (tmp_path / "cache/index_changed_meta.json").write_text("[]", encoding="utf-8")

    assert update_fast._load_detect_changed_outputs() is None
    assert "invalid detect-changed output shape" in capsys.readouterr().err

    (tmp_path / "cache/index_changed.json").write_text("{not json", encoding="utf-8")
    assert update_fast._load_detect_changed_outputs() is None
    assert "failed to read detect-changed outputs" in capsys.readouterr().err
