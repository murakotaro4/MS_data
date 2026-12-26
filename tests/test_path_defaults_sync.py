from __future__ import annotations

import argparse
import ast
import re
from pathlib import Path
from types import ModuleType

import pytest

from ms_data import tasks
from ms_data.audit import (
    audit_index_vs_msdata,
    audit_labels,
    audit_official_overrides,
    detect_msdata_rollbacks,
)
from ms_data.core import paths
from ms_data.net.cache_http import CacheConfig
from ms_data.pipeline import generate_provenance, update_msdata, update_weapons
from ms_data.reporting import (
    build_atwiki_quality_report,
    build_source_excerpt,
    prune_reports,
)
from ms_data.scraping import custom_parts, scrape_msdata
from ms_data.scraping import defaults as scrape_defaults
from ms_data.validation import (
    validate_custom_parts,
    validate_generated_reports,
    validate_msdata,
    validate_official_overrides_schema,
    validate_report_contract,
    validate_weapons,
)


def _as_posix(value: str | Path) -> str:
    return value.as_posix() if isinstance(value, Path) else Path(value).as_posix()


PATH_DEFAULTS = (
    (paths.MSDATA, tasks.DEFAULT_MSDATA),
    (paths.INDEX_JSON, tasks.DEFAULT_INDEX_OUT),
    (paths.DETAILS_JSONL, tasks.DEFAULT_DETAILS_OUT),
    (paths.DETAILS_JSON, tasks.DEFAULT_DETAILS_JSON),
    (paths.HTML_CACHE_DIR, tasks.DEFAULT_HTML_DIR),
    (paths.REPORTS_DIR, tasks.DEFAULT_REPORTS_DIR),
    (paths.LABELS_RAW_JSONL, tasks.DEFAULT_LABELS_OUT),
    (paths.OFFICIAL_OVERRIDES_DIR, tasks.DEFAULT_OVERRIDES_DIR),
    (paths.OFFICIAL_OVERRIDES_SCHEMA, tasks.DEFAULT_OFFICIAL_OVERRIDES_SCHEMA),
    (paths.REPORTS_MANIFEST, tasks.DEFAULT_REPORTS_MANIFEST),
    (paths.REPORT_SCHEMAS_DIR, tasks.DEFAULT_REPORT_SCHEMA_DIR),
    (paths.CHANGED_INDEX_JSON, tasks.DEFAULT_CHANGED_INDEX_OUT),
    (paths.CHANGED_INDEX_META_JSON, tasks.DEFAULT_CHANGED_META_OUT),
    (paths.DETAIL_FETCH_STATE_JSON, tasks.DEFAULT_DETAIL_FETCH_STATE),
    (
        paths.FIELD_COMPLETENESS_ALLOWLIST,
        tasks.DEFAULT_FIELD_COMPLETENESS_ALLOWLIST,
    ),
    (paths.WEAPONS_JSON, tasks.DEFAULT_WEAPONS),
    (paths.WEAPONS_SCHEMA, tasks.DEFAULT_WEAPONS_SCHEMA),
)


@pytest.mark.parametrize(("canonical", "task_default"), PATH_DEFAULTS)
def test_tasks_path_defaults_are_posix_aliases(
    canonical: Path, task_default: str
) -> None:
    assert isinstance(canonical, Path)
    assert task_default == canonical.as_posix()


@pytest.mark.parametrize(
    ("argv", "expected"),
    (
        (
            ["index"],
            {
                "out": paths.INDEX_JSON,
                "fetch_stats_out": paths.FETCH_STATS_JSON,
            },
        ),
        (
            ["details", "--in", "input.json"],
            {
                "out": paths.DETAILS_JSONL,
                "detail_fetch_state_out": paths.DETAIL_FETCH_STATE_JSON,
                "fetch_stats_out": paths.FETCH_STATS_JSON,
            },
        ),
        (
            ["all"],
            {
                "out": paths.DETAILS_JSONL,
                "detail_fetch_state_out": paths.DETAIL_FETCH_STATE_JSON,
                "fetch_stats_out": paths.FETCH_STATS_JSON,
            },
        ),
        (
            ["detect-changed", "--in", "input.json"],
            {
                "out": paths.CHANGED_INDEX_JSON,
                "meta_out": paths.CHANGED_INDEX_META_JSON,
                "reports_dir": paths.REPORTS_DIR,
                "msdata": paths.MSDATA,
                "detail_fetch_state": paths.DETAIL_FETCH_STATE_JSON,
            },
        ),
        (
            ["labels", "--in", "input.json"],
            {"out": paths.LABELS_RAW_JSONL},
        ),
    ),
)
def test_scrape_msdata_argparse_path_defaults(
    argv: list[str], expected: dict[str, Path]
) -> None:
    args = scrape_msdata.build_parser().parse_args(argv)
    for attribute, canonical in expected.items():
        assert _as_posix(getattr(args, attribute)) == canonical.as_posix()


class _ParsedArgs(Exception):
    def __init__(self, namespace: argparse.Namespace) -> None:
        super().__init__()
        self.namespace = namespace


def _capture_main_args(
    monkeypatch: pytest.MonkeyPatch,
    module: ModuleType,
    argv: list[str],
) -> argparse.Namespace:
    original = argparse.ArgumentParser.parse_args

    def capture(
        parser: argparse.ArgumentParser,
        args: list[str] | None = None,
        namespace: argparse.Namespace | None = None,
    ) -> argparse.Namespace:
        parsed = original(parser, args, namespace)
        raise _ParsedArgs(parsed)

    with monkeypatch.context() as context:
        context.setattr(argparse.ArgumentParser, "parse_args", capture)
        with pytest.raises(_ParsedArgs) as captured:
            module.main(argv)
    return captured.value.namespace


@pytest.mark.parametrize(
    ("module", "argv", "expected"),
    (
        (
            build_atwiki_quality_report,
            ["--report-date", "20260829", "--source-run-id", "1", "--out", "x"],
            {
                "index": paths.INDEX_JSON,
                "changed_index": paths.CHANGED_INDEX_JSON,
                "changed_meta": paths.CHANGED_INDEX_META_JSON,
                "detail_fetch_state": paths.DETAIL_FETCH_STATE_JSON,
                "details_json": paths.DETAILS_JSON,
                "details_jsonl": paths.DETAILS_JSONL,
                "current_msdata": paths.MSDATA,
                "fetch_stats": paths.FETCH_STATS_JSON,
            },
        ),
        (
            update_msdata,
            [],
            {
                "output": paths.MSDATA,
                "official_overrides_dir": paths.OFFICIAL_OVERRIDES_DIR,
            },
        ),
        (
            validate_msdata,
            [],
            {"path": paths.MSDATA, "schema": paths.MSDATA_SCHEMA},
        ),
        (
            validate_official_overrides_schema,
            [],
            {
                "overrides_dir": paths.OFFICIAL_OVERRIDES_DIR,
                "schema": paths.OFFICIAL_OVERRIDES_SCHEMA,
            },
        ),
        (
            validate_generated_reports,
            [],
            {
                "reports_dir": paths.REPORTS_DIR,
                "schema_dir": paths.REPORT_SCHEMAS_DIR,
            },
        ),
        (
            validate_report_contract,
            ["--mode", "ci"],
            {
                "manifest": paths.REPORTS_MANIFEST,
                "reports_dir": paths.REPORTS_DIR,
            },
        ),
        (prune_reports, [], {"manifest": paths.REPORTS_MANIFEST}),
        (
            audit_index_vs_msdata,
            [],
            {"index": paths.INDEX_JSON, "ms": paths.MSDATA},
        ),
        (
            audit_labels,
            [],
            {"input": paths.LABELS_RAW_JSONL, "out": paths.LABEL_AUDIT_LATEST},
        ),
        (
            detect_msdata_rollbacks,
            ["--old", "old.json", "--new", "new.json", "--out", "out.md"],
            {"official_overrides_dir": paths.OFFICIAL_OVERRIDES_DIR},
        ),
        (
            audit_official_overrides,
            ["--out", "out.md"],
            {
                "overrides_dir": paths.OFFICIAL_OVERRIDES_DIR,
                "current": paths.MSDATA,
            },
        ),
        (
            update_weapons,
            [],
            {
                "index": paths.INDEX_JSON,
                "html_dir": paths.HTML_CACHE_DIR,
                "weapons": paths.WEAPONS_JSON,
                "msdata": paths.MSDATA,
            },
        ),
        (
            validate_weapons,
            [],
            {
                "weapons": paths.WEAPONS_JSON,
                "schema": paths.WEAPONS_SCHEMA,
            },
        ),
        (
            validate_custom_parts,
            [],
            {
                "path": paths.CUSTOM_PARTS,
                "schema": paths.CUSTOM_PARTS_SCHEMA,
            },
        ),
        (
            build_source_excerpt,
            ["--report-date", "20261224", "--out", "out.md"],
            {
                "old": paths.MSDATA_BEFORE,
                "new": paths.MSDATA,
                "html_dir": paths.HTML_CACHE_DIR,
            },
        ),
    ),
)
def test_main_argparse_path_defaults(
    monkeypatch: pytest.MonkeyPatch,
    module: ModuleType,
    argv: list[str],
    expected: dict[str, Path],
) -> None:
    args = _capture_main_args(monkeypatch, module, argv)
    for attribute, canonical in expected.items():
        assert _as_posix(getattr(args, attribute)) == canonical.as_posix()


def test_generate_provenance_argparse_path_defaults() -> None:
    args = generate_provenance.parse_args(
        ["--date", "20260829", "--diff", "diff.md", "--out", "out.json"]
    )
    expected = {
        "index": paths.INDEX_JSON,
        "details_jsonl": paths.DETAILS_JSONL,
        "details_json": paths.DETAILS_JSON,
        "msdata": paths.MSDATA,
        "html_dir": paths.HTML_CACHE_DIR,
    }
    for attribute, canonical in expected.items():
        assert _as_posix(getattr(args, attribute)) == canonical.as_posix()


def test_load_official_overrides_default_remains_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: Path | None = None

    def fake_loader(
        directory: Path, *, valid_value_keys: set[str]
    ) -> dict[str, dict[str, update_msdata.OfficialOverrideValue]]:
        nonlocal received
        directory.exists()
        received = directory
        assert valid_value_keys == update_msdata.OFFICIAL_OVERRIDE_VALUE_KEYS
        return {}

    monkeypatch.setattr(
        update_msdata._official_overrides, "load_official_overrides", fake_loader
    )

    assert update_msdata.load_official_overrides() == {}
    assert isinstance(received, Path)
    assert received == paths.OFFICIAL_OVERRIDES_DIR


def test_cache_config_root_defaults_to_html_cache_dir() -> None:
    assert CacheConfig().root == paths.HTML_CACHE_DIR


def test_tasks_msdata_before_uses_paths_constant() -> None:
    assert paths.MSDATA_BEFORE.as_posix() == "msData.before.json"


@pytest.mark.parametrize(
    "argv",
    (
        ["details", "--in", "input.json"],
        ["all"],
        ["labels", "--in", "input.json"],
    ),
)
def test_scrape_msdata_rate_and_ttl_defaults_match_shared_defaults(
    argv: list[str],
) -> None:
    args = scrape_msdata.build_parser().parse_args(argv)
    assert args.rate == scrape_defaults.DEFAULT_CLI_RATE == 1.0
    assert args.ttl == scrape_defaults.DEFAULT_TTL


def test_index_url_and_ttl_are_single_sourced() -> None:
    assert tasks.INDEX_URL is scrape_defaults.INDEX_URL
    assert scrape_msdata.INDEX_URL is scrape_defaults.INDEX_URL
    assert tasks.DEFAULT_TTL is scrape_defaults.DEFAULT_TTL
    assert scrape_msdata.build_parser().parse_args(["index"]).url == tasks.INDEX_URL


def test_custom_parts_argparse_defaults_match_ssot() -> None:
    args = custom_parts.build_parser().parse_args([])
    assert _as_posix(args.out) == paths.CUSTOM_PARTS.as_posix()
    assert args.ttl == scrape_defaults.DEFAULT_TTL


_REPO_PATH_LITERAL = re.compile(
    r"^(?:cache/|reports(?:/|$)|msData(?:\.before)?\.json$|schema/|"
    r"data/(?!auto-update-)|reports_manifest\.json$)"
)


def _extract_repo_path_literal(node: ast.AST | None) -> str | None:
    """Path(...) や .as_posix() で包まれた文字列を含め、既定パス直書きを抽出する。"""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value if _REPO_PATH_LITERAL.match(node.value) else None
    if isinstance(node, ast.Call):
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "as_posix"
            and not node.args
        ):
            return _extract_repo_path_literal(func.value)
        if (
            (isinstance(func, ast.Name) and func.id == "Path")
            or (isinstance(func, ast.Attribute) and func.attr == "Path")
        ) and len(node.args) == 1:
            return _extract_repo_path_literal(node.args[0])
    return None


def find_literal_repo_path_defaults(source: str, filename: str) -> list[str]:
    """ms_data/ 配下の既定パス直書き（default= / getattr / .get / or / 引数既定 / DEFAULT_*）を AST で検出する。"""
    tree = ast.parse(source, filename=filename)
    offenders: list[str] = []

    def check(expr: ast.AST | None) -> None:
        if literal := _extract_repo_path_literal(expr):
            offenders.append(
                f"{filename}:{getattr(expr, 'lineno', 0)}: パス既定値 {literal!r} "
                "を直書きせず ms_data.core.paths の定数を参照してください"
            )

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg == "default":
                    check(kw.value)
            if (
                isinstance(node.func, ast.Name)
                and node.func.id == "getattr"
                and len(node.args) >= 3
            ):
                check(node.args[2])
            elif (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and len(node.args) >= 2
            ):
                check(node.args[1])
        elif isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            for fallback in node.values[1:]:
                check(fallback)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for default_expr in (*node.args.defaults, *node.args.kw_defaults):
                check(default_expr)
        elif (
            isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id.startswith("DEFAULT_")
                for target in node.targets
            )
        ) or (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id.startswith("DEFAULT_")
        ):
            check(node.value)

    return offenders


def test_no_literal_repository_path_defaults_outside_core_paths() -> None:
    """パス既定の直書き再発防止: ms_data/ 配下の既定値・フォールバックを AST 走査する。"""
    package_root = Path(tasks.__file__).resolve().parent
    offenders: list[str] = []
    for source in sorted(package_root.rglob("*.py")):
        if source.name == "paths.py":
            continue
        rel = source.relative_to(package_root).as_posix()
        offenders.extend(
            find_literal_repo_path_defaults(source.read_text(encoding="utf-8"), rel)
        )
    assert offenders == [], "\n".join(offenders)


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ('ap.add_argument("--out", default="cache/index.json")', "cache/index.json"),
        (
            'ap.add_argument(\n    "--weapons",\n    default=Path("data/weapons.json"),\n)',
            "data/weapons.json",
        ),
        (
            'getattr(args, "detail_fetch_state_out", "cache/detail_fetch_state.json")',
            "cache/detail_fetch_state.json",
        ),
        (
            'getattr(args, "detail_fetch_state", "") or "cache/detail_fetch_state.json"',
            "cache/detail_fetch_state.json",
        ),
        ('manifest["naming"].get("reports_root", "reports")', "reports"),
        ('def load(path: str = "msData.json") -> None:\n    pass\n', "msData.json"),
        ('DEFAULT_OUT = "data/custom_parts.json"', "data/custom_parts.json"),
    ],
)
def test_literal_path_default_checker_detects_fallbacks(
    code: str, expected: str
) -> None:
    violations = find_literal_repo_path_defaults(code, "sample.py")
    assert len(violations) == 1
    assert expected in violations[0]
    assert "ms_data.core.paths" in violations[0]


@pytest.mark.parametrize(
    "code",
    [
        'ap.add_argument("--out", default=paths.INDEX_JSON.as_posix())',
        'getattr(args, "detail_fetch_state_out", paths.DETAIL_FETCH_STATE_JSON)',
        'getattr(args, "detail_fetch_state", "") or paths.DETAIL_FETCH_STATE_JSON',
        'raise RuntimeError("cache/html がディレクトリではありません")',
        'head_ref.startswith("data/auto-update-")',
        'f.get("filename") == "msData.json"',
    ],
)
def test_literal_path_default_checker_allows_ssot_and_non_defaults(code: str) -> None:
    assert find_literal_repo_path_defaults(code, "sample.py") == []


def test_tasks_rate_default_remains_two_requests_per_second() -> None:
    assert tasks.DEFAULT_RATE == scrape_defaults.DEFAULT_RATE == 2.0
