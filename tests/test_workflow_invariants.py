"""GitHub Actions ワークフロー全体の不変条件を強制する契約テスト。

AGENTS.md / CLAUDE.md の運用ルールおよび過去の障害修正（a856d7f / 42665d0 /
feca593）で繰り返し求められた以下の条件を全ワークフロー横断で自動検証する:
1. 全ワークフローの全ジョブに `timeout-minutes` が設定されていること。
2. 秘密情報（GMAIL_* / CODEX_TRIGGER_PAT / CLOUDFLARE_*）が `vars.` へ移されたり、
   `echo` / `printf` で値が展開出力されていないこと。
3. `setup-uv-env` を使わずに実行するジョブ（notify_failure / cleanup_auto_update_prs
   等）が呼び出す `python -m ms_data.*` モジュールは、関数内の遅延 import を含む
   推移的依存のすべてが標準ライブラリのみで完結すること（ワークフローから対象を動的抽出）。
4. 全ワークフローの `python -m ms_data.*` 呼び出しが `importlib.util.find_spec`
   で解決できること。
"""

from __future__ import annotations

import ast
import importlib.util
import re
import subprocess
import sys
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from workflow_contract import ROOT, WORKFLOWS_DIR

ACTIONS_DIR = ROOT / ".github/actions"

PROTECTED_SECRETS = (
    "GMAIL_ADDRESS",
    "GMAIL_APP_PASSWORD",
    "GMAIL_TO",
    "CODEX_TRIGGER_PAT",
    "CLOUDFLARE_API_TOKEN",
    "CLOUDFLARE_ACCOUNT_ID",
)

_SECRET_ALT = "|".join(PROTECTED_SECRETS)
_FORBIDDEN_VARS_RE = re.compile(rf"\bvars\.({_SECRET_ALT})\b")
_SECRET_VALUE_EXPANSION_RE = re.compile(
    rf"(?:\$\{{?(?:{_SECRET_ALT})\b|\$\{{\{{\s*secrets\.)"
)
# Inline step syntax can have a YAML list marker and an outer scalar quote.
_INLINE_RUN_RE = re.compile(r"""^\s*(?:-\s+)?run\s*:\s*['"]?""")
_ECHO_OR_PRINTF_RE = re.compile(r"^\s*(?:echo|printf)\b")
_PYTHON_MODULE_RE = re.compile(r"\bpython3?\s+-m\s+(ms_data\.[A-Za-z0-9_.]+)")
_TIMEOUT_RE = re.compile(r"^    timeout-minutes:\s*(\d+)\s*(?:#.*)?$")
_JOB_HEADER_RE = re.compile(r"^  ([A-Za-z0-9_-]+):\s*(?:#.*)?$")


@dataclass
class WorkflowJob:
    name: str
    timeout_minutes: int | None = None
    uses_uv: bool = False
    python_modules: list[str] = field(default_factory=list)


def parse_workflow_jobs(text: str) -> list[WorkflowJob]:
    """ワークフロー YAML からジョブ単位の timeout / uv 利用 / python -m 呼び出しを抽出する。"""
    jobs: list[WorkflowJob] = []
    in_jobs = False
    current: WorkflowJob | None = None

    for line in text.splitlines():
        if re.match(r"^jobs:\s*(?:#.*)?$", line):
            in_jobs = True
            continue
        if in_jobs and re.match(r"^[A-Za-z]", line):
            in_jobs = False
            current = None
            continue
        if not in_jobs:
            continue

        job_match = _JOB_HEADER_RE.match(line)
        if job_match:
            current = WorkflowJob(name=job_match.group(1))
            jobs.append(current)
            continue
        if current is None:
            continue

        timeout_match = _TIMEOUT_RE.match(line)
        if timeout_match:
            current.timeout_minutes = int(timeout_match.group(1))
        if "setup-uv-env" in line or "uv sync" in line:
            current.uses_uv = True
        for module in _PYTHON_MODULE_RE.findall(line):
            if module not in current.python_modules:
                current.python_modules.append(module)

    return jobs


def find_missing_job_timeouts(text: str, filename: str) -> list[str]:
    """timeout-minutes が未設定または 0 以下のジョブを返す。"""
    offenders: list[str] = []
    for job in parse_workflow_jobs(text):
        if job.timeout_minutes is None or job.timeout_minutes <= 0:
            offenders.append(
                f"{filename} (job `{job.name}`): timeout-minutes を正の整数で設定してください"
            )
    return offenders


def find_secret_hygiene_violations(text: str, filename: str) -> list[str]:
    """秘密情報の vars. 参照や echo/printf での値展開を検出する。"""
    offenders: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        vars_match = _FORBIDDEN_VARS_RE.search(line)
        if vars_match:
            secret = vars_match.group(1)
            offenders.append(
                f"{filename}:{lineno}: `{secret}` は vars. ではなく secrets.{secret} "
                "経由で渡してください"
            )
        command = _INLINE_RUN_RE.sub("", line, count=1)
        if _ECHO_OR_PRINTF_RE.search(command) and _SECRET_VALUE_EXPANSION_RE.search(
            command
        ):
            offenders.append(
                f"{filename}:{lineno}: public リポジトリのログ露出を防ぐため秘密情報を "
                "echo / printf で出力しないでください"
            )
    return offenders


def _module_to_path(module_name: str, root: Path = ROOT) -> Path | None:
    rel = Path(*module_name.split("."))
    py_file = root / f"{rel}.py"
    if py_file.is_file():
        return py_file
    pkg_init = root / rel / "__init__.py"
    if pkg_init.is_file():
        return pkg_init
    return None


def _resolve_relative_module(
    current_module: str, is_package: bool, level: int, target: str | None
) -> str:
    parts = current_module.split(".")
    base = parts if is_package else parts[:-1]
    trim = level - 1
    prefix = base[: len(base) - trim] if trim > 0 else base
    if target:
        return ".".join([*prefix, target])
    return ".".join(prefix)


def _extract_imports_from_source(
    source: str, module_name: str, *, is_package: bool
) -> list[tuple[str, int]]:
    """AST 上のすべての import（関数内の遅延 import を含む）を抽出する。"""
    tree = ast.parse(source, filename=module_name)
    imports: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append((alias.name, node.lineno))
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                base = _resolve_relative_module(
                    module_name, is_package, node.level, node.module
                )
            else:
                base = node.module or ""
            if base:
                imports.append((base, node.lineno))
                for alias in node.names:
                    if alias.name != "*":
                        imports.append((f"{base}.{alias.name}", node.lineno))
    return imports


def find_third_party_imports_in_closure(
    entry_module: str,
    *,
    root: Path = ROOT,
    source_overrides: dict[str, str] | None = None,
) -> list[str]:
    """entry_module から到達可能な全 ms_data モジュールを走査し、サードパーティ依存を返す。

    関数内の遅延 import（例: 42665d0^ の update_mail_html -> bs4）も検出するため
    importlib ではなく AST で推移閉包を辿る。
    """
    overrides = source_overrides or {}
    visited: set[str] = set()
    queue: list[tuple[str, list[str]]] = [(entry_module, [entry_module])]
    violations: list[str] = []

    while queue:
        module_name, chain = queue.pop(0)
        if module_name in visited:
            continue
        visited.add(module_name)

        if module_name in overrides:
            source = overrides[module_name]
            is_pkg = False
        else:
            path = _module_to_path(module_name, root)
            if path is None:
                continue
            source = path.read_text(encoding="utf-8")
            is_pkg = path.name == "__init__.py"

        for imported, lineno in _extract_imports_from_source(
            source, module_name, is_package=is_pkg
        ):
            top = imported.split(".")[0]
            if top == "ms_data":
                candidate = imported
                while candidate.startswith("ms_data"):
                    if candidate in overrides or _module_to_path(candidate, root):
                        if candidate not in visited:
                            queue.append((candidate, [*chain, candidate]))
                        break
                    if "." not in candidate:
                        break
                    candidate = candidate.rsplit(".", 1)[0]
            elif top not in sys.stdlib_module_names:
                path_str = " -> ".join([*chain, f"{imported} (L{lineno})"])
                violations.append(path_str)

    return violations


def check_module_stdlib_only(module_name: str) -> subprocess.CompletedProcess[str]:
    """サードパーティ import を遮断したサブプロセスで module_name の import も確認する。"""
    code = textwrap.dedent(
        f"""
        import importlib
        import sys

        class BlockThirdParty:
            def find_spec(self, name, path=None, target=None):
                top = name.split(".")[0]
                if top not in sys.stdlib_module_names and top != "ms_data":
                    raise ImportError(f"third-party module blocked: {{name}}")

        sys.meta_path.insert(0, BlockThirdParty())
        importlib.import_module({module_name!r})
        """
    )
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )


def _all_workflow_files() -> list[Path]:
    files = sorted(WORKFLOWS_DIR.glob("*.yml"))
    assert files, f"no workflow files found in {WORKFLOWS_DIR}"
    return files


def test_every_workflow_job_declares_timeout_minutes() -> None:
    offenders: list[str] = []
    for path in _all_workflow_files():
        offenders.extend(
            find_missing_job_timeouts(path.read_text(encoding="utf-8"), path.name)
        )
    assert offenders == [], "\n".join(offenders)


def test_workflows_and_actions_preserve_secret_hygiene() -> None:
    targets = [*_all_workflow_files(), *sorted(ACTIONS_DIR.rglob("action.yml"))]
    offenders: list[str] = []
    for path in targets:
        rel = path.relative_to(ROOT).as_posix()
        offenders.extend(
            find_secret_hygiene_violations(path.read_text(encoding="utf-8"), rel)
        )
    assert offenders == [], "\n".join(offenders)


def test_all_workflow_python_modules_resolve_with_find_spec() -> None:
    """全ワークフローの `python -m ms_data.*` が実在するモジュールであることを確認する。"""
    discovered: list[tuple[str, str, str]] = []
    for path in _all_workflow_files():
        for job in parse_workflow_jobs(path.read_text(encoding="utf-8")):
            for module in job.python_modules:
                discovered.append((path.name, job.name, module))

    assert discovered, "no `python -m ms_data.*` invocations found in workflows"
    missing: list[str] = []
    for workflow_name, job_name, module in discovered:
        try:
            spec = importlib.util.find_spec(module)
        except ModuleNotFoundError:
            spec = None
        if spec is None:
            missing.append(f"{workflow_name} (job `{job_name}`): `{module}`")
    assert (
        missing == []
    ), "ワークフローから参照されたモジュールが見つかりません:\n" + "\n".join(missing)


def test_non_uv_workflow_python_entrypoints_are_stdlib_only() -> None:
    """setup-uv-env 未使用ジョブから呼ばれる ms_data モジュールを動的抽出し検証する。"""
    discovered: list[tuple[str, str, str]] = []
    for path in _all_workflow_files():
        for job in parse_workflow_jobs(path.read_text(encoding="utf-8")):
            if not job.uses_uv:
                for module in job.python_modules:
                    discovered.append((path.name, job.name, module))

    # 既知の uv 未使用ワークフロー 2 本が取りこぼされず抽出されることも確認する。
    discovered_modules = {module for _, _, module in discovered}
    assert {
        "ms_data.gh.notify_failure",
        "ms_data.gh.cleanup_auto_update_prs",
    }.issubset(discovered_modules)

    failures: list[str] = []
    for workflow_name, job_name, module in discovered:
        ast_violations = find_third_party_imports_in_closure(module)
        if ast_violations:
            joined = "\n  ".join(ast_violations)
            failures.append(
                f"{workflow_name} (job `{job_name}`): `{module}` は uv なしで実行されるため "
                f"サードパーティ依存（遅延 import 含む）を持てません:\n  {joined}"
            )
        result = check_module_stdlib_only(module)
        if result.returncode != 0:
            failures.append(
                f"{workflow_name} (job `{job_name}`): `{module}` の標準ライブラリ限定 import が失敗:\n"
                f"{result.stderr.strip()}"
            )
    assert failures == [], "\n\n".join(failures)


def test_timeout_checker_detects_missing_timeout() -> None:
    yaml = textwrap.dedent(
        """\
        jobs:
          build:
            runs-on: ubuntu-latest
            steps:
              - run: echo ok
        """
    )
    violations = find_missing_job_timeouts(yaml, "sample.yml")
    assert len(violations) == 1
    assert "timeout-minutes" in violations[0]


@pytest.mark.parametrize(
    ("yaml_line", "expected"),
    [
        ("          GMAIL_ADDRESS: ${{ vars.GMAIL_ADDRESS }}", "secrets.GMAIL_ADDRESS"),
        (
            "          CLOUDFLARE_API_TOKEN: ${{ vars.CLOUDFLARE_API_TOKEN }}",
            "secrets.CLOUDFLARE_API_TOKEN",
        ),
        ('          echo "$GMAIL_APP_PASSWORD"', "echo / printf"),
        (
            '          printf "%s\\n" "${{ secrets.CODEX_TRIGGER_PAT }}"',
            "echo / printf",
        ),
    ],
)
def test_secret_hygiene_checker_detects_leaks(yaml_line: str, expected: str) -> None:
    violations = find_secret_hygiene_violations(yaml_line, "sample.yml")
    assert len(violations) == 1
    assert expected in violations[0]


def test_stdlib_closure_checker_detects_transitive_lazy_third_party_import() -> None:
    violations = find_third_party_imports_in_closure(
        "ms_data.gh.notify_failure",
        source_overrides={
            "ms_data.notify.notice_html": (
                "from ms_data.notify.update_mail_html import _inline_styles\n"
            )
        },
    )
    assert any("bs4" in v for v in violations)


@pytest.mark.parametrize(
    "step",
    [
        '    - run: echo "$GMAIL_APP_PASSWORD"',
        '      run: echo "${{ secrets.CODEX_TRIGGER_PAT }}"',
        """      run: 'printf "%s" "$CLOUDFLARE_API_TOKEN"'""",
        '      run: "echo ${GMAIL_ADDRESS}"',
        '      run: |\n        printf "%s" "$GMAIL_TO"',
    ],
)
def test_secret_output_is_flagged_in_inline_and_block_steps(step: str) -> None:
    violations = find_secret_hygiene_violations("steps:\n" + step, "action.yml")
    assert len(violations) == 1, violations
    assert "echo / printf" in violations[0]
    assert "GMAIL" not in violations[0]


def test_secret_guard_ignores_names_comments_and_normal_uses() -> None:
    steps = """
    - name: echo "$GMAIL_ADDRESS"
      # run: echo "${{ secrets.CODEX_TRIGGER_PAT }}"
      run: echo "count=$COUNT"
      env:
        GMAIL_ADDRESS: ${{ secrets.GMAIL_ADDRESS }}
    """
    assert not find_secret_hygiene_violations(steps, "action.yml")
