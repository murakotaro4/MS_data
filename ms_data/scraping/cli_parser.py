"""`scrape_msdata` CLI のサブコマンド引数パーサ定義。"""

from __future__ import annotations

import argparse
from pathlib import Path

from ms_data.core import paths
from ms_data.scraping import defaults
from ms_data.scraping.defaults import INDEX_URL


def _add_cache_args(
    parser: argparse.ArgumentParser,
    *,
    with_rate: bool = False,
    with_fetch_stats: bool = False,
) -> None:
    """キャッシュ取得・ネットワーク制御の共通引数を追加する。"""
    if with_rate:
        parser.add_argument(
            "--rate", type=float, default=defaults.DEFAULT_CLI_RATE, help="req/sec"
        )
        parser.add_argument(
            "--limit", type=int, default=0, help="最大レコード数（0=制限なし）"
        )
    parser.add_argument(
        "--ttl",
        default=defaults.DEFAULT_TTL,
        help="キャッシュTTL（例: 7d, 72h, 3600s）",
    )
    parser.add_argument("--no-network", action="store_true")
    parser.add_argument("--force", action="store_true")
    if with_fetch_stats:
        parser.add_argument(
            "--fetch-stats-out",
            default=paths.FETCH_STATS_JSON.as_posix(),
            help="ネットワーク取得統計の出力先（空文字で無効化）",
        )


def build_parser(description: str | None = None) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=description)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_idx = sub.add_parser(
        "index", help="一覧ページから機体URLを抽出（キャッシュ対応）"
    )
    p_idx.add_argument("--url", default=INDEX_URL)
    p_idx.add_argument("--out", default=paths.INDEX_JSON.as_posix())
    _add_cache_args(p_idx, with_fetch_stats=True)

    p_det = sub.add_parser(
        "details", help="詳細ページからステータスを抽出しJSONL出力（キャッシュ対応）"
    )
    p_det.add_argument("--in", dest="input", required=True)
    p_det.add_argument("--out", default=paths.DETAILS_JSONL.as_posix())
    _add_cache_args(p_det, with_rate=True, with_fetch_stats=True)
    p_det.add_argument(
        "--detail-fetch-state-out", default=paths.DETAIL_FETCH_STATE_JSON.as_posix()
    )
    p_det.add_argument(
        "--changed-only",
        action="store_true",
        help="セマンティック変化がないページをスキップ（コメント等の更新は無視）",
    )
    p_det.add_argument(
        "--overrides-dir", type=Path, default=paths.OFFICIAL_OVERRIDES_DIR
    )

    p_detect = sub.add_parser(
        "detect-changed",
        help="MS一覧の更新経過から再取得対象ページだけを抽出",
    )
    p_detect.add_argument("--in", dest="input", required=True)
    p_detect.add_argument("--out", default=paths.CHANGED_INDEX_JSON.as_posix())
    p_detect.add_argument(
        "--meta-out", default=paths.CHANGED_INDEX_META_JSON.as_posix()
    )
    p_detect.add_argument("--reports-dir", default=paths.REPORTS_DIR.as_posix())
    p_detect.add_argument("--previous-provenance", default="")
    p_detect.add_argument("--msdata", default=paths.MSDATA.as_posix())
    p_detect.add_argument("--freshness-window", default="1h")
    p_detect.add_argument(
        "--detail-fetch-state", default=paths.DETAIL_FETCH_STATE_JSON.as_posix()
    )
    p_detect.add_argument("--stale-detail-days", default="14")
    p_detect.add_argument("--min-age-coverage", type=float, default=0.95)
    p_detect.add_argument("--force-full", action="store_true")
    p_detect.add_argument(
        "--revalidate",
        action="store_true",
        help="一覧の更新経過と前回取得時刻を直接比較して再取得対象を選ぶ（週次再検証）",
    )
    p_detect.add_argument("--now", default="")
    p_detect.add_argument(
        "--overrides-dir", type=Path, default=paths.OFFICIAL_OVERRIDES_DIR
    )

    p_lbl = sub.add_parser(
        "labels", help="行見出しの揺らぎ監査用データを抽出（キャッシュ対応）"
    )
    p_lbl.add_argument("--in", dest="input", required=True)
    p_lbl.add_argument("--out", default=paths.LABELS_RAW_JSONL.as_posix())
    _add_cache_args(p_lbl, with_rate=True)

    return ap
