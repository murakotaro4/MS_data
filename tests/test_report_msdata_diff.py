from collections import Counter
from datetime import datetime
from pathlib import Path
from textwrap import dedent

import pytest

from ms_data.reporting import report_msdata_diff as rmd
from ms_data.reporting.report_msdata_diff import build_report_lines

from helpers import write_json

_FIXED_NOW = datetime(2026, 3, 7, 12, 34, 56)


def _fullst(name: str, level: int = 1, points: int | None = None) -> dict:
    return {"name": name, "level": level, "points": points}


def _build_diff(old, new, **kwargs):
    return build_report_lines(
        old, new, generated_at=_FIXED_NOW, list_limit=10, **kwargs
    )


def _run_diff_cli(
    tmp_path: Path,
    old_data: list[dict],
    new_data: list[dict],
    *,
    out: Path | None = None,
    extra_args: list[str] | None = None,
) -> tuple[int, Path]:
    old, new = tmp_path / "old.json", tmp_path / "new.json"
    out_path = out or tmp_path / "diff.md"
    write_json(old, old_data)
    write_json(new, new_data)
    argv = [
        "--old", str(old),
        "--new", str(new),
        "--out", str(out_path),
        *(extra_args or []),
    ]  # fmt: skip
    return rmd.main(argv), out_path


def test_build_report_lines_golden():
    old = [
        {"MS名": "A_LV1", "コスト": 300, "HP": 100},
        {"MS名": "B_LV1", "コスト": 350, "HP": 200},
    ]
    new = [
        {"MS名": "A_LV1", "コスト": 300, "HP": 110, "新項目": 1},
        {"MS名": "C_LV1", "コスト": 320, "HP": 150},
    ]
    lines, summary = _build_diff(
        old,
        new,
        old_label="old.json",
        new_label="new.json",
        notes=["基準データ: old", "比較先データ: new"],
    )

    expected = (
        dedent(
            """
        # msData 差分レポート (20260307)

        - 生成日時: 2026-03-07 12:34:56
        - 比較対象: `old.json` → `new.json`
        - 基準データ: old
        - 比較先データ: new

        ## サマリ
        - レコード数: 2 → 2 | +1 -1 ~1
        - グローバル項目数: 3 → 4 | +1 -0
        - 追加された項目: 新項目
        - 削除された項目: なし

        ## 変更項目の頻度（上位）
        | 項目 | 件数 |
        | --- | --- |
        | HP | 1 |

        ## レコード単位で新規追加された項目（頻度）
        | 項目 | 件数 |
        | --- | --- |
        | 新項目 | 1 |

        ## レコード単位で削除された項目（頻度）
        | 項目 | 件数 |
        | --- | --- |
        | なし |  |

        ## 追加レコード一覧

        - 件数: 1

        ### C
        | LV | 属性 | コスト | HP | スピード | 高速移動 | スラスター | 射撃 | 格闘 | スロット(近/中/遠) | fullst |
        | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
        | LV1 |  | 320 | 150 |  |  |  |  |  |  | 0 |

        ## 削除レコード一覧

        - 件数: 1

        ### B
        | LV | 属性 | コスト | HP | スピード | 高速移動 | スラスター | 射撃 | 格闘 | スロット(近/中/遠) | fullst |
        | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
        | LV1 |  | 350 | 200 |  |  |  |  |  |  | 0 |

        ## 変更レコード一覧

        - 件数: 1

        ### A
        | LV | 項目 | 変更前 | 変更後 |
        | --- | --- | --- | --- |
        | LV1 | 新項目 |  | 1 |
        | LV1 | HP | 100 | 110 |
        """
        )
        .strip()
        .splitlines()
        + [""]
    )

    assert summary == "records: 2 -> 2 | +1 -1 ~1"
    assert lines == expected


def test_changed_records_are_grouped_by_base_ms_name():
    old = [{"MS名": "A_LV1", "HP": 100}, {"MS名": "A_LV2", "HP": 200}]
    new = [{"MS名": "A_LV1", "HP": 110}, {"MS名": "A_LV2", "HP": 210}]
    lines, _ = _build_diff(old, new)

    changed_section = lines[lines.index("## 変更レコード一覧") :]
    assert changed_section.count("### A") == 1
    assert "| LV | 項目 | 変更前 | 変更後 |" in changed_section
    assert "| LV1 | HP | 100 | 110 |" in changed_section
    assert "| LV2 | HP | 200 | 210 |" in changed_section


def test_fullst_change_has_detail_table():
    old = [{"MS名": "A_LV2", "fullst": [_fullst("強行出撃"), _fullst("AD-PA")]}]
    new = [{"MS名": "A_LV2", "fullst": [_fullst("AD-PA"), _fullst("強行出撃")]}]
    lines, _ = _build_diff(old, new)

    assert "| LV2 | fullst | 2件 | 2件 |" in lines
    assert "LV2 fullst 明細（変更後No順）:" in lines
    assert (
        "| 変更前 No | 変更後 No | 名称 | Lv | 変更前 points | 変更後 points |"
    ) in lines
    assert "| 2 | 1 | AD\\-PA | 1 | null | null |" in lines
    assert "| 1 | 2 | 強行出撃 | 1 | null | null |" in lines
    assert lines.index("| 2 | 1 | AD\\-PA | 1 | null | null |") < lines.index(
        "| 1 | 2 | 強行出撃 | 1 | null | null |"
    )


def test_fullst_detail_table_uses_new_order_for_added_rows():
    existing = [
        _fullst("耐格闘装甲補強", 1, 1580),
        _fullst("シールド構造強化", 4, 3180),
        _fullst("AD-PA", 3, 4740),
    ]
    added = [
        _fullst("シールド構造強化"),
        _fullst("複合拡張パーツスロット"),
        _fullst("AD-PA"),
    ]
    lines, _ = _build_diff(
        [{"MS名": "A_LV2", "fullst": existing}],
        [{"MS名": "A_LV2", "fullst": [*added, *existing]}],
    )

    added_first = "|  | 1 | シールド構造強化 | 1 |  | null |"
    shifted_existing = "| 1 | 4 | 耐格闘装甲補強 | 1 | 1580 | 1580 |"
    assert added_first in lines
    assert shifted_existing in lines
    assert lines.index(added_first) < lines.index(shifted_existing)


@pytest.mark.parametrize(
    ("content", "expected_err"),
    [(None, "開けません"), ("{not json", "パースに失敗")],
    ids=["missing_file", "invalid_json"],
)
def test_load_json_exits_on_error(tmp_path, capsys, content, expected_err):
    path = tmp_path / "target.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        rmd.load_json(path)
    assert exc.value.code == 1
    assert expected_err in capsys.readouterr().err


def test_format_value_variants():
    assert rmd.format_value(None) == "null"
    assert rmd.format_value(12) == "12"
    assert rmd.format_value("a\nb") == "a\\\\nb"
    assert rmd.format_value([1, "x"]) == r'\[1, "x"\]'
    long = rmd.format_value("a" * 200, max_len=10)
    assert len(long) == 10 and long.endswith("…")


def test_format_field_value_fullst_summary():
    items = [_fullst(f"n{i}", i, i) for i in range(7)]
    items[0] = {"name": "n0", "level": 0}
    text = rmd.format_field_value("fullst", items)
    assert text.startswith("7件")
    assert "未設定" in text
    assert "他1件" in text
    assert "非dict" in rmd.format_field_value("fullst", ["非dict"])
    assert "null" in rmd.format_field_value("fullst", [_fullst("x")])
    assert rmd.format_field_value("HP", 100) == "100"


def test_format_fullst_summary_and_level_label():
    assert rmd.format_fullst_summary([1, 2]) == "2件"
    assert rmd.format_fullst_summary("x") == "x"
    assert rmd.level_label("A_LV3") == "LV3"
    assert rmd.level_label("A") == "LV不明"


def test_append_counter_table_sorts_and_limits():
    lines: list[str] = []
    rmd.append_counter_table(lines, Counter({"b": 1, "a": 1, "c": 5}), limit=2)
    body = [ln for ln in lines if ln.startswith("|")]
    assert "c" in body[2] and "a" in body[3]
    assert not any("b" in ln.split("|")[1] for ln in body[2:])


def test_record_table_row_slots_and_fullst():
    row = rmd.record_table_row(
        "A_LV1", {"近スロット": 1, "中スロット": 2, "遠スロット": 3}
    )
    assert row[0] == "A\\_LV1"
    assert row[-2] == "1/2/3"
    assert row[-1] == "0"
    assert rmd.record_table_row("A", {})[-2] == ""
    assert rmd.record_ms_table_row("A_LV2", {})[0] == "LV2"


def test_main_writes_report_and_prints_summary(tmp_path, capsys):
    rc, out = _run_diff_cli(
        tmp_path,
        [{"MS名": "A_LV1", "HP": 100}],
        [{"MS名": "A_LV1", "HP": 120}],
        out=tmp_path / "sub" / "diff.md",
        extra_args=["--print-summary"],
    )
    assert rc == 0
    assert out.exists()
    assert "| LV1 | HP | 100 | 120 |" in out.read_text(encoding="utf-8")
    assert capsys.readouterr().out.strip() != ""


def test_main_without_print_summary_is_silent(tmp_path, capsys):
    rc, _ = _run_diff_cli(tmp_path, [], [])
    assert rc == 0
    assert capsys.readouterr().out == ""


def test_main_returns_1_when_output_not_writable(tmp_path, capsys):
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    rc, _ = _run_diff_cli(tmp_path, [], [], out=blocker / "diff.md")
    assert rc == 1
    assert "書き込みに失敗" in capsys.readouterr().err
