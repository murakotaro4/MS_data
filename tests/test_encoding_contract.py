"""テキスト I/O と subprocess(text=True) の UTF-8 明示を強制する契約テスト。

Linux の既定ロケールは UTF-8 だが、CI マトリクスの Windows 環境では cp932/cp1252 が
既定になるため、encoding 省略がテストや gh 呼び出しで繰り返し障害を起こしてきた。
Ruff の PLW1514 は preview 限定かつ Path.read_text / write_text / subprocess を
検査しないため、AST 走査でリポジトリ全体の再発を防止する。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCAN_ROOTS = (ROOT / "ms_data", ROOT / "tests")

_NON_TEXT_OPEN_RECEIVERS = frozenset({"tarfile", "zipfile", "gzip", "lzma", "bz2"})
_SUBPROCESS_CALLS = frozenset({"run", "Popen", "check_output"})


def _const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _is_true_const(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def _dict_literal_keys(node: ast.Dict) -> dict[str, ast.AST]:
    result: dict[str, ast.AST] = {}
    for key, value in zip(node.keys, node.values, strict=True):
        key_str = _const_str(key)
        if key_str is not None:
            result[key_str] = value
    return result


def _open_mode(call: ast.Call, *, is_method: bool) -> str | None:
    pos_index = 0 if is_method else 1
    if len(call.args) > pos_index:
        return _const_str(call.args[pos_index])
    for kw in call.keywords:
        if kw.arg == "mode":
            return _const_str(kw.value)
    return None


def _has_keyword(call: ast.Call, name: str) -> bool:
    return any(kw.arg == name for kw in call.keywords)


def _check_subprocess_call(
    call: ast.Call,
    filename: str,
    local_dicts: dict[str, dict[str, ast.AST]],
) -> str | None:
    kw_map = {kw.arg: kw.value for kw in call.keywords if kw.arg is not None}
    starred = [kw.value for kw in call.keywords if kw.arg is None]

    is_text = _is_true_const(kw_map.get("text")) or _is_true_const(
        kw_map.get("universal_newlines")
    )
    has_encoding = "encoding" in kw_map

    for value in starred:
        mapping: dict[str, ast.AST] | None = None
        if isinstance(value, ast.Dict):
            mapping = _dict_literal_keys(value)
        elif isinstance(value, ast.Name):
            mapping = local_dicts.get(value.id)
        if mapping is None:
            continue
        if _is_true_const(mapping.get("text")) or _is_true_const(
            mapping.get("universal_newlines")
        ):
            is_text = True
        if "encoding" in mapping:
            has_encoding = True

    if is_text and not has_encoding:
        return (
            f'{filename}:{call.lineno}: subprocess(text=True) に encoding="utf-8" を'
            "明示してください"
        )
    return None


def find_missing_encoding_in_source(source: str, filename: str) -> list[str]:
    """Python ソースを AST 走査し、encoding 省略のテキスト I/O を返す。"""
    tree = ast.parse(source, filename=filename)
    offenders: list[str] = []

    def visit_scope(node: ast.AST, local_dicts: dict[str, dict[str, ast.AST]]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            local_dicts = {}
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
            keys = _dict_literal_keys(node.value)
            for target in node.targets:
                if isinstance(target, ast.Name):
                    local_dicts[target.id] = keys
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and isinstance(node.value, ast.Dict)
        ):
            local_dicts[node.target.id] = _dict_literal_keys(node.value)

        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == "open":
                mode = _open_mode(node, is_method=False)
                if not (mode and "b" in mode) and not (
                    _has_keyword(node, "encoding") or len(node.args) >= 4
                ):
                    offenders.append(
                        f'{filename}:{node.lineno}: open() に encoding="utf-8" を'
                        "明示してください"
                    )
            elif isinstance(func, ast.Attribute):
                attr = func.attr
                if attr == "read_text":
                    if not (_has_keyword(node, "encoding") or len(node.args) >= 1):
                        offenders.append(
                            f'{filename}:{node.lineno}: read_text() に encoding="utf-8" '
                            "を明示してください"
                        )
                elif attr == "write_text":
                    if not (_has_keyword(node, "encoding") or len(node.args) >= 2):
                        offenders.append(
                            f'{filename}:{node.lineno}: write_text() に encoding="utf-8" '
                            "を明示してください"
                        )
                elif attr == "open":
                    receiver = func.value
                    if not (
                        isinstance(receiver, ast.Name)
                        and receiver.id in _NON_TEXT_OPEN_RECEIVERS
                    ):
                        mode = _open_mode(node, is_method=True)
                        if not (mode and "b" in mode) and not (
                            _has_keyword(node, "encoding") or len(node.args) >= 3
                        ):
                            offenders.append(
                                f'{filename}:{node.lineno}: .open() に '
                                'encoding="utf-8" を明示してください'
                            )
                elif (
                    attr in _SUBPROCESS_CALLS
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "subprocess"
                ):
                    violation = _check_subprocess_call(node, filename, local_dicts)
                    if violation:
                        offenders.append(violation)

        for child in ast.iter_child_nodes(node):
            visit_scope(child, local_dicts)

    visit_scope(tree, {})
    return offenders


def test_all_python_files_explicitly_specify_text_encoding() -> None:
    """ms_data/ と tests/ の全テキスト I/O で encoding 明示を強制する。"""
    offenders: list[str] = []
    for root in SCAN_ROOTS:
        for path in sorted(root.rglob("*.py")):
            rel = path.relative_to(ROOT).as_posix()
            offenders.extend(
                find_missing_encoding_in_source(path.read_text(encoding="utf-8"), rel)
            )
    assert offenders == [], "\n".join(offenders)


@pytest.mark.parametrize(
    ("code", "expected_fragment"),
    [
        ("path.read_text()", "read_text()"),
        ('path.write_text("x")', "write_text()"),
        ('path.open("r")', ".open()"),
        ('open("a.txt", "w")', "open()"),
        ('subprocess.run(["echo"], text=True)', "subprocess(text=True)"),
        (
            'def f():\n    kw = {"text": True}\n    subprocess.run(["echo"], **kw)\n',
            "subprocess(text=True)",
        ),
    ],
)
def test_checker_detects_missing_encoding(code: str, expected_fragment: str) -> None:
    violations = find_missing_encoding_in_source(code, "sample.py")
    assert len(violations) == 1
    assert expected_fragment in violations[0]
    assert 'encoding="utf-8"' in violations[0]


@pytest.mark.parametrize(
    "code",
    [
        'path.read_text(encoding="utf-8")',
        'path.read_text("utf-8")',
        'path.write_text("x", encoding="utf-8")',
        'path.write_text("x", "utf-8")',
        'path.open("rb")',
        'path.open("w", encoding="utf-8")',
        'open("a.bin", "wb")',
        'open("a.txt", "r", encoding="utf-8")',
        'tarfile.open("a.tar.xz", "r:xz")',
        'subprocess.run(["echo"], text=True, encoding="utf-8")',
        'subprocess.run(["echo"], capture_output=True)',
        'def f():\n    kw = {"text": True, "encoding": "utf-8"}\n    subprocess.run(["echo"], **kw)\n',
    ],
)
def test_checker_allows_explicit_encoding_and_binary_io(code: str) -> None:
    assert find_missing_encoding_in_source(code, "sample.py") == []
