"""JSON の読み込みと JSONL→JSON 配列変換の共通ユーティリティ。

読み込み関数は例外をそのまま送出する（SystemExit への変換やログ出力は呼び出し元の責務）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


def load_json(path: Path | str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_json_or_default(path: Path | None, default: Any) -> Any:
    """ファイルが無い場合に default を返す寛容版。"""
    if path is None or not path.exists():
        return default
    return load_json(path)


def load_json_dict_or_default(
    path: Path | None, default: dict[str, Any] | None = None
) -> dict[str, Any]:
    """JSON オブジェクトを返す。ファイル不存在・非 dict（null/配列等）時は default。"""
    fallback = {} if default is None else dict(default)
    if path is None or not path.exists():
        return fallback
    data = load_json(path)
    return data if isinstance(data, dict) else fallback


def load_json_list_or_default(
    path: Path | None, default: list[Any] | None = None
) -> list[Any]:
    """JSON 配列を返す。ファイル不存在・非 list（null/オブジェクト等）時は default。"""
    fallback = [] if default is None else list(default)
    if path is None or not path.exists():
        return fallback
    data = load_json(path)
    return data if isinstance(data, list) else fallback


def convert_jsonl_to_json(input_path: Path | str, output_path: Path | str) -> int:
    """JSONL ファイルを JSON 配列ファイルに変換し、終了コード（0/1）を返す。"""
    src = Path(input_path)
    dst = Path(output_path)

    if not src.exists():
        print(f"Error: 入力ファイルが見つかりません: {src}", file=sys.stderr)
        return 1

    records: list[Any] = []
    try:
        with src.open("r", encoding="utf-8") as f:
            for line_num, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError as e:
                    print(
                        f"Warning: 行 {line_num} のJSON解析に失敗しました: {e}",
                        file=sys.stderr,
                    )
                    continue
    except Exception as e:
        print(f"Error: ファイル読み込みエラー: {e}", file=sys.stderr)
        return 1

    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        with dst.open("w", encoding="utf-8") as f:
            json.dump(records, f, ensure_ascii=False, indent=2)
        print(f"Converted {len(records)} records to {dst}", flush=True)
        return 0
    except Exception as e:
        print(f"Error: ファイル書き込みエラー: {e}", file=sys.stderr)
        return 1
