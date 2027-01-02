"""JSONL→JSON配列変換（core.json_io）と import-details のテスト。"""

import json
import os
import subprocess
import sys
from pathlib import Path

from ms_data.core import task_runner
from ms_data.core.json_io import convert_jsonl_to_json
from ms_data.pipeline import update_fast


def test_converts_jsonl_to_array(tmp_path, capsys):
    src = tmp_path / "details.jsonl"
    src.write_text(
        '{"MS名": "ガンダム_LV1"}\n\n{"MS名": "ジム_LV1"}\n',
        encoding="utf-8",
    )
    out = tmp_path / "nested" / "details.json"

    rc = convert_jsonl_to_json(src, out)

    assert rc == 0
    expected = json.dumps(
        [{"MS名": "ガンダム_LV1"}, {"MS名": "ジム_LV1"}],
        ensure_ascii=False,
        indent=2,
    )
    raw = out.read_bytes()
    assert raw == expected.replace("\n", os.linesep).encode("utf-8")
    assert not raw.endswith((b"\n", b"\r"))
    assert "Converted 2 records" in capsys.readouterr().out


def test_skips_invalid_json_lines(tmp_path, capsys):
    src = tmp_path / "details.jsonl"
    src.write_text(
        '{"ok": 1}\n{broken json}\n{"ok": 2}\n',
        encoding="utf-8",
    )
    out = tmp_path / "details.json"

    rc = convert_jsonl_to_json(src, out)

    assert rc == 0
    assert json.loads(out.read_text(encoding="utf-8")) == [{"ok": 1}, {"ok": 2}]
    captured = capsys.readouterr()
    assert "Warning: 行 2 のJSON解析に失敗しました" in captured.err


def test_missing_input_returns_error(tmp_path, capsys):
    rc = convert_jsonl_to_json(tmp_path / "missing.jsonl", tmp_path / "out.json")

    assert rc == 1
    assert "入力ファイルが見つかりません" in capsys.readouterr().err


def test_undecodable_input_returns_read_error(tmp_path, capsys):
    src = tmp_path / "details.jsonl"
    src.write_bytes(b'{"ok": 1}\n\xff\xfe\n')
    out = tmp_path / "details.json"

    rc = convert_jsonl_to_json(src, out)

    assert rc == 1
    assert "ファイル読み込みエラー" in capsys.readouterr().err
    assert not out.exists()


def test_unwritable_output_returns_write_error(tmp_path, capsys):
    src = tmp_path / "details.jsonl"
    src.write_text('{"ok": 1}\n', encoding="utf-8")
    out = tmp_path / "out_dir"
    out.mkdir()  # 出力先がディレクトリのため書き込みに失敗する

    rc = convert_jsonl_to_json(src, out)

    assert rc == 1
    assert "ファイル書き込みエラー" in capsys.readouterr().err


def test_import_details_converts_and_invokes_update_msdata(monkeypatch, tmp_path):
    src = tmp_path / "details.jsonl"
    src.write_text('{"MS名": "ガンダム_LV1"}\n', encoding="utf-8")
    out = tmp_path / "details.json"
    monkeypatch.setenv("DETAILS_OUT", str(src))
    monkeypatch.setenv("DETAILS_JSON", str(out))
    calls: list[tuple[str, tuple[str, ...]]] = []
    monkeypatch.setattr(
        task_runner,
        "run_python_module",
        lambda module, *args: calls.append((module, args)) or 0,
    )

    assert update_fast.import_details() == 0
    assert json.loads(out.read_text(encoding="utf-8")) == [{"MS名": "ガンダム_LV1"}]
    assert calls == [("ms_data.pipeline.update_msdata", ("-i", str(out)))]


def test_import_details_stops_on_conversion_error(monkeypatch, tmp_path):
    monkeypatch.setenv("DETAILS_OUT", str(tmp_path / "missing.jsonl"))
    monkeypatch.setenv("DETAILS_JSON", str(tmp_path / "details.json"))
    calls: list[tuple[str, tuple[str, ...]]] = []
    monkeypatch.setattr(
        task_runner,
        "run_python_module",
        lambda module, *args: calls.append((module, args)) or 0,
    )

    assert update_fast.import_details() == 1
    assert calls == []


def test_import_details_flushes_conversion_log_before_child_output(tmp_path):
    src = tmp_path / "details.jsonl"
    src.write_text('{"MS名": "ガンダム_LV1"}\n', encoding="utf-8")
    out = tmp_path / "details.json"
    log = tmp_path / "stdout.log"
    script = (
        "import subprocess, sys\n"
        "from ms_data.core import task_runner\n"
        "from ms_data.pipeline import update_fast\n"
        "def fake_run(module, *args):\n"
        "    return subprocess.run(\n"
        "        [sys.executable, '-c', 'print(\"CHILD_OUT\")'], check=False\n"
        "    ).returncode\n"
        "task_runner.run_python_module = fake_run\n"
        "raise SystemExit(update_fast.import_details())\n"
    )
    env = {
        **os.environ,
        "DETAILS_OUT": str(src),
        "DETAILS_JSON": str(out),
        "PYTHONUTF8": "1",
    }
    env.pop("PYTHONUNBUFFERED", None)
    with log.open("wb") as fp:
        res = subprocess.run(
            [sys.executable, "-c", script],
            cwd=Path(__file__).resolve().parents[1],
            stdout=fp,
            stderr=subprocess.PIPE,
            env=env,
            check=False,
        )

    assert res.returncode == 0
    lines = log.read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("Converted 1 records to ")
    assert lines[1] == "CHILD_OUT"
