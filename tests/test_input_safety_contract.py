"""JSON 形状前提のクラッシュと非有限浮動小数点（inf / nan）の再発を防止する契約テスト。

過去の修正履歴で同種のバグが集中して再発したため（a2c6a05 / 77c529b / 84d9fc5 /
6158066 / 338f3ec）、以下の不変条件を AST 検査と単体テストで強制する:
1. ms_data/ 配下で生の float() を直接呼ばず、ms_data.core.env.parse_finite_float() を
   経由して inf / -inf / nan を必ず拒否する。
2. load_json_or_default(..., {}) や load_json_or_default(...).get(...) のように
   非 dict JSON（null / 配列等）で AttributeError を起こす呼び出しを禁止し、
   load_json_dict_or_default / load_json_list_or_default を使わせる。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from ms_data.audit import audit_official_overrides
from ms_data.core.env import env_float, parse_finite_float
from ms_data.core.json_io import load_json_dict_or_default, load_json_list_or_default
from ms_data.pipeline import report_detection_summary
from ms_data.scraping.text_values import parse_ttl

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = ROOT / "ms_data"
ENV_MODULE_REL = "ms_data/core/env.py"


def _is_load_json_or_default_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id == "load_json_or_default"
    if isinstance(func, ast.Attribute):
        return func.attr == "load_json_or_default"
    return False


def find_raw_float_calls(source: str, filename: str) -> list[str]:
    """ms_data/core/env.py 以外での生の float() 呼び出しを検出する。"""
    if filename == ENV_MODULE_REL:
        return []
    tree = ast.parse(source, filename=filename)
    offenders: list[str] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "float"
        ):
            offenders.append(
                f"{filename}:{node.lineno}: 生の float() ではなく "
                "ms_data.core.env.parse_finite_float() を使って inf / nan を拒否してください"
            )
    return offenders


def find_unsafe_json_default_calls(source: str, filename: str) -> list[str]:
    """型未検証の load_json_or_default(..., {}) や直結 .get() / 添字を検出する。"""
    tree = ast.parse(source, filename=filename)
    offenders: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and _is_load_json_or_default_call(
            node.value
        ):
            offenders.append(
                f"{filename}:{node.lineno}: load_json_or_default() に属性アクセスを直結せず "
                "load_json_dict_or_default() / load_json_list_or_default() を使ってください"
            )
        elif isinstance(node, ast.Subscript) and _is_load_json_or_default_call(
            node.value
        ):
            offenders.append(
                f"{filename}:{node.lineno}: load_json_or_default() に添字アクセスを直結せず "
                "load_json_dict_or_default() / load_json_list_or_default() を使ってください"
            )
        elif _is_load_json_or_default_call(node):
            assert isinstance(node, ast.Call)
            if len(node.args) >= 2 and isinstance(node.args[1], ast.Dict):
                offenders.append(
                    f"{filename}:{node.lineno}: load_json_or_default(..., {{}}) ではなく "
                    "load_json_dict_or_default() を使って非 dict JSON（null/配列等）を防いでください"
                )
    return offenders


def test_no_raw_float_calls_outside_core_env() -> None:
    offenders: list[str] = []
    for path in sorted(PACKAGE_ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        offenders.extend(find_raw_float_calls(path.read_text(encoding="utf-8"), rel))
    assert offenders == [], "\n".join(offenders)


def test_no_unsafe_load_json_or_default_calls() -> None:
    offenders: list[str] = []
    for path in sorted(PACKAGE_ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        offenders.extend(
            find_unsafe_json_default_calls(path.read_text(encoding="utf-8"), rel)
        )
    assert offenders == [], "\n".join(offenders)


@pytest.mark.parametrize(
    "raw", ["inf", "-inf", "nan", "NaN", "Infinity", "1e999", "-1e999"]
)
def test_finite_float_parsers_reject_non_finite_values(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    with pytest.raises(ValueError, match="must be finite"):
        parse_finite_float(raw, name="rate")

    monkeypatch.setenv("MSDATA_TEST_FINITE", raw)
    with pytest.raises(ValueError, match="MSDATA_TEST_FINITE must be finite"):
        env_float("MSDATA_TEST_FINITE", 2.0)

    with pytest.raises(ValueError, match="ttl must be finite"):
        parse_ttl(raw)


@pytest.mark.parametrize("payload", ["null", "[]", '"text"', "123", "true"])
def test_load_json_dict_or_default_falls_back_on_non_dict(
    tmp_path: Path, payload: str
) -> None:
    path = tmp_path / "data.json"
    path.write_text(payload, encoding="utf-8")
    assert load_json_dict_or_default(path) == {}
    assert load_json_dict_or_default(path, {"k": 1}) == {"k": 1}


@pytest.mark.parametrize("payload", ["null", "{}", '"text"', "123", "true"])
def test_load_json_list_or_default_falls_back_on_non_list(
    tmp_path: Path, payload: str
) -> None:
    path = tmp_path / "data.json"
    path.write_text(payload, encoding="utf-8")
    assert load_json_list_or_default(path) == []
    assert load_json_list_or_default(path, [1]) == [1]


def test_typed_json_loaders_return_missing_defaults_without_aliasing(
    tmp_path: Path,
) -> None:
    default_dict = {"a": 1}
    default_list = [1]
    res_dict = load_json_dict_or_default(tmp_path / "missing.json", default_dict)
    res_list = load_json_list_or_default(tmp_path / "missing.json", default_list)
    res_dict["b"] = 2
    res_list.append(2)
    assert default_dict == {"a": 1}
    assert default_list == [1]
    assert load_json_dict_or_default(None) == {}
    assert load_json_list_or_default(None) == []


def test_audit_official_overrides_survives_non_object_auxiliary_json(
    tmp_path: Path,
) -> None:
    overrides_dir = tmp_path / "overrides"
    overrides_dir.mkdir()
    current = tmp_path / "current.json"
    current.write_text("[]", encoding="utf-8")
    changed_meta = tmp_path / "changed_meta.json"
    changed_meta.write_text("null", encoding="utf-8")
    index = tmp_path / "index.json"
    index.write_text("{}", encoding="utf-8")
    fetch_state = tmp_path / "fetch_state.json"
    fetch_state.write_text("[]", encoding="utf-8")
    out = tmp_path / "audit.md"

    rc = audit_official_overrides.main(
        [
            "--overrides-dir",
            str(overrides_dir),
            "--current",
            str(current),
            "--index",
            str(index),
            "--detail-fetch-state",
            str(fetch_state),
            "--changed-meta",
            str(changed_meta),
            "--out",
            str(out),
        ]
    )
    assert rc == 0
    assert out.exists()


@pytest.mark.parametrize(
    "raw_value",
    ["null", '"abc"', "1e999", "-1e999", "true", "[]", "{}", "-1", "0.5", '"-5"'],
)
def test_report_detection_summary_rejects_unreadable_candidate_count(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], raw_value: str
) -> None:
    meta = tmp_path / "meta.json"
    meta.write_text(f'{{"candidate_count": {raw_value}}}', encoding="utf-8")

    rc = report_detection_summary.main(
        [
            "--meta",
            str(meta),
            "--update-mode",
            "fast",
            "--github-output",
            str(tmp_path / "out"),
            "--step-summary",
            str(tmp_path / "summary"),
        ]
    )

    assert rc == 2
    assert not (tmp_path / "out").exists()
    assert not (tmp_path / "summary").exists()
    assert "error: invalid candidate_count in meta file" in capsys.readouterr().err


def test_large_integer_converts_to_a_validation_error() -> None:
    with pytest.raises(ValueError, match="quota must be finite"):
        parse_finite_float(10**400, name="quota")


@pytest.mark.parametrize("raw", [0, 7, "7", 7.0])
def test_integral_count_from_legacy_meta(raw) -> None:
    assert report_detection_summary._outputs({"candidate_count": raw})[
        "candidate_count"
    ] == int(raw)
