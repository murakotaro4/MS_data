"""環境変数の取得ヘルパー（ワークフロー・CLI からの設定値解決に使用）。"""

from __future__ import annotations

import math
import os


def parse_finite_float(raw: str | int | float, *, name: str = "value") -> float:
    """有限の浮動小数点数へ変換する。inf / -inf / nan は ValueError にする。"""
    try:
        value = float(raw)
    except OverflowError:
        raise ValueError(f"{name} must be finite") from None
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite: {raw!r}")
    return value


def env_str(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    return value


def env_int(name: str, default: int) -> int:
    value = env_str(name)
    if value is None:
        return default
    return int(value)


def env_float(name: str, default: float) -> float:
    value = env_str(name)
    if value is None:
        return default
    return parse_finite_float(value, name=name)


def env_flag(name: str) -> bool:
    value = (env_str(name, "") or "").strip().lower()
    return value not in {"", "0", "false", "no", "off"}
