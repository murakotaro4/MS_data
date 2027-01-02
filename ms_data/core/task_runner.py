"""タスクランナーとパイプライン共通の環境変数解決・サブプロセス実行ヘルパー。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from ms_data.core.env import env_flag, env_str


def env(name: str, default: str | Path) -> str:
    """default 付き env_str の str 確定版（戻り値が None にならない）。"""
    fallback = default.as_posix() if isinstance(default, Path) else default
    return env_str(name, fallback) or fallback


def run_python_module(module: str, *args: str) -> int:
    """現在の Python インタープリタで `python -m <module> ...` を実行する。"""
    completed = subprocess.run((sys.executable, "-m", module, *args), check=False)
    return int(completed.returncode)


def require_env(name: str) -> str:
    """必須の環境変数を取得する（未設定なら即終了）。"""
    value = env_str(name)
    if value is None:
        raise SystemExit(f"ERROR: environment variable {name} is required")
    return value


def optional_arg(flag: str, env_name: str) -> list[str]:
    """環境変数が設定されていれば `[flag, 値]`、未設定・空なら空リスト。"""
    value = env_str(env_name)
    return [flag, value] if value else []


def switch(flag: str, env_name: str) -> list[str]:
    """真偽の環境変数が立っていれば `[flag]`、そうでなければ空リスト。"""
    return [flag] if env_flag(env_name) else []


def network_flags() -> list[str]:
    """NO_NET / FORCE 環境変数をスクレイパー共通の CLI フラグに変換する。"""
    return [*switch("--no-network", "NO_NET"), *switch("--force", "FORCE")]
