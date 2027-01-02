"""機体詳細ページの HTML 解析。

`parse_details()` が入口で、ステータステーブルから LV ごとのレコードを組み立て、
パーツスロット・属性・出撃可否・環境適正・旋回値の正規化・強化リスト（fullst）を
順に適用する。適用順には依存関係がある:

1. build_base_records      — ステータステーブル → LV ごとの基本値
2. apply_parts_slots       — パーツスロット表の値を併合
3. apply_attr              — テーブル div の id から属性（汎用/強襲/支援）を推定
4. apply_deployment_and_env — 出撃可否・環境適正をページ全体から推定（ms_data.scraping.deployment）
5. apply_deployment_fallbacks — 出撃可否が取れない場合に旋回値の有無から推定（同上）
   （旋回値を見るため 1 の後、6 の前である必要がある）
6. normalize_turn_values   — 片側出撃機体の旋回キーを正しい側へ入れ替え（同上）
   （出撃可否確定後でないと判定できない）
7. apply_required_value_fallbacks — 欠損しがちな必須値（スラスター）を前 LV から補完
8. apply_fullst_fallback   — 強化リストの併合（ms_data.scraping.fullst）
9. filter_complete_records — 必須項目が揃った LV のみ残す
"""

from __future__ import annotations

import re
from typing import Any

from bs4 import BeautifulSoup, Tag

from ms_data.core.labels import FIELD_MAP, clean_text, normalize_row_label
from ms_data.scraping.deployment import (
    apply_deployment_and_env,
    apply_deployment_fallbacks,
    normalize_turn_values,
)
from ms_data.scraping.fullst import apply_fullst_fallback, parse_fullst_by_ms_level
from ms_data.scraping.text_values import (
    is_counter_placeholder,
    looks_like_ticket_count,
    to_int,
)


def extract_title(soup: BeautifulSoup) -> str:
    """ページタイトルから機体名部分を取り出す（例: "F90［MZ仕様］ - 機動戦士..."）。"""
    title = soup.title.get_text(" ") if soup.title else ""
    return title.split(" - ")[0].strip()


def levels_from_table(table: Tag) -> list[int]:
    """ステータステーブルの見出し行から MS レベル一覧（LV1, LV2, ...）を得る。"""
    # 1) thead優先
    thead = table.find("thead")
    headers = []
    if thead:
        headers = [clean_text(th.get_text(" ")) for th in thead.find_all("th")]
    # 2) thead が無い/空なら、最初に LV を含む行の th 群を使う
    if not headers:
        for tr in table.find_all("tr"):
            ths = tr.find_all("th")
            if not ths:
                continue
            texts = [clean_text(th.get_text(" ")) for th in ths]
            if any(re.search(r"LV\d+", t) for t in texts):
                headers = texts
                break
    lv: list[int] = []
    for t in headers[1:]:  # 先頭列は項目名 or 属性名
        m = re.search(r"LV(\d+)", t, re.IGNORECASE)
        if m:
            lv.append(int(m.group(1)))
    return lv


def expand_cells(cells: list[Tag], n_levels: int) -> list[str | None]:
    """td 群を colspan を展開しつつ LV 数に合わせた値リストにする。"""
    vals: list[str | None] = []
    for td in cells:
        colspan = int(td.get("colspan", 1))
        txt = clean_text(td.get_text(" "))
        vals.extend([txt] * colspan)
    # 長すぎる場合は切る、短ければNoneで埋める
    if len(vals) > n_levels:
        vals = vals[:n_levels]
    while len(vals) < n_levels:
        vals.append(None)
    return vals


def find_detail_table(soup: BeautifulSoup) -> tuple[Tag | None, Tag | None]:
    """ステータステーブルとその親 div（属性推定に使う）を探す。

    優先: id="table_{kyoushu|hanyou|sien}" の div 内のテーブル。
    フォールバック: "LV\\d+" を含む最初のテーブル。
    """
    tbl_div = soup.find(id=re.compile(r"^table_(kyoushu|hanyou|sien)$"))
    table = tbl_div.find("table") if tbl_div else None
    if not table:
        for candidate in soup.find_all("table"):
            if candidate.find(string=re.compile(r"LV\d+")):
                table = candidate
                break
    return tbl_div, table


# FIELD_MAP の値のうち、整数化せず文字列のまま保持するフィールド
_TEXT_FIELDS = ("格闘判定力", "カウンター", "レアリティ", "必要階級")


def extract_row_labels(table: Tag | None) -> tuple[list[str], list[str]]:
    """ステータス表の行見出しを (raw, normalized) の重複なしリストで返す。

    ラベル監査（`scrape_msdata labels` → `audit_labels`）用。出現順を保つ。
    """
    raw_labels: list[str] = []
    normalized_labels: list[str] = []
    if table is None:
        return raw_labels, normalized_labels
    seen_raw: set[str] = set()
    seen_norm: set[str] = set()
    for tr in table.find_all("tr"):
        th = tr.find("th")
        if not th:
            continue
        rname = clean_text(th.get_text(" "))
        nname = normalize_row_label(rname)
        if rname and rname not in seen_raw:
            raw_labels.append(rname)
            seen_raw.add(rname)
        if nname and nname not in seen_norm:
            normalized_labels.append(nname)
            seen_norm.add(nname)
    return raw_labels, normalized_labels


def build_base_records(
    table: Tag, name: str, levels: list[int]
) -> dict[int, dict[str, Any]]:
    """ステータステーブルから LV ごとの基本レコードを組み立てる。

    行見出しを FIELD_MAP（core.labels）で正規化キーに変換し、
    数値フィールドは整数化、_TEXT_FIELDS は文字列のまま格納する。
    """
    per_level: dict[int, dict[str, Any]] = {
        lv: {"MS名": f"{name}_LV{lv}"} for lv in levels
    }

    for tr in table.find_all("tr"):
        th = tr.find("th")
        if not th:
            continue
        row_name = clean_text(th.get_text(" "))
        key_name = FIELD_MAP.get(row_name)
        if key_name is None:
            key_name = FIELD_MAP.get(normalize_row_label(row_name))
        if key_name is None:
            continue

        values = expand_cells(tr.find_all("td"), len(levels))
        for lv, val in zip(levels, values, strict=False):
            if val is None:
                continue
            if key_name in _TEXT_FIELDS:
                text = clean_text(val)
                # 新規作成ページではカウンター欄にテンプレートの候補羅列が
                # 残っていることがあるため、未記入として空にする
                if key_name == "カウンター" and is_counter_placeholder(text):
                    text = ""
                # 隣接行のチケット数が必要階級へ誤配置された場合は寄せ替える
                if key_name == "必要階級" and looks_like_ticket_count(text):
                    iv = to_int(text)
                    if iv is not None and "必要リサイクルチケット" not in per_level[lv]:
                        per_level[lv]["必要リサイクルチケット"] = iv
                    text = ""
                per_level[lv][key_name] = text
                continue

            iv = to_int(val)
            if iv is not None:
                per_level[lv][key_name] = iv
    return per_level


# パーツスロット表の行見出し → 正規キー
PARTS_SLOT_ROWS = {
    "近距離": "近スロット",
    "中距離": "中スロット",
    "遠距離": "遠スロット",
}


def find_parts_slot_table(soup: BeautifulSoup) -> Tag | None:
    """「パーツスロット」見出し直後の表を返す。"""
    for h3 in soup.find_all("h3"):
        if "パーツスロット" in h3.get_text():
            return h3.find_next_sibling("table")
    return None


def apply_parts_slots(
    soup: BeautifulSoup, per_level: dict[int, dict[str, Any]], levels: list[int]
) -> None:
    """「パーツスロット」見出し直後の表から近/中/遠スロット値を併合する。"""
    parts_table = find_parts_slot_table(soup)
    if not parts_table:
        return

    for tr in parts_table.find_all("tr"):
        th = tr.find("th")
        if not th:
            continue
        dst_key = PARTS_SLOT_ROWS.get(clean_text(th.get_text(" ")))
        if not dst_key:
            continue
        values = expand_cells(tr.find_all("td"), len(levels))
        for lv, val in zip(levels, values, strict=False):
            iv = to_int(val or "")
            if iv is not None:
                per_level[lv][dst_key] = iv


def infer_attr_from_table_div(tbl_div: Tag | None) -> str | None:
    """テーブル親 div の id（table_kyoushu 等）から属性名を推定する。"""
    if not tbl_div or not isinstance(tbl_div, Tag):
        return None
    match = re.search(r"table_(kyoushu|hanyou|sien)", tbl_div.get("id", ""))
    if not match:
        return None
    attr_map = {"kyoushu": "強襲", "hanyou": "汎用", "sien": "支援"}
    return attr_map.get(match.group(1))


def apply_attr(
    per_level: dict[int, dict[str, Any]], levels: list[int], attr: str | None
) -> None:
    """全 LV に属性（汎用/強襲/支援）を設定する。"""
    if not attr:
        return
    for lv in levels:
        per_level[lv]["属性"] = attr


# 完全なレコードとみなすために必須のフィールド群
BASE_REQUIRED = {
    "HP",
    "スピード",
    "スラスター",
    "高速移動",
    "射撃補正",
    "格闘補正",
    "耐ビーム補正",
    "耐実弾補正",
    "耐格闘補正",
    "近スロット",
    "中スロット",
    "遠スロット",
}
# 必須フィールドのうち、欠損時に前 LV の値で補完してよいもの
FALLBACKABLE_REQUIRED_KEYS = {"スラスター"}


def has_turn_value(rec: dict[str, Any]) -> bool:
    """旋回値（地上または宇宙）を持つか。レコード完全性判定の一部。"""
    return ("旋回_地上_通常時" in rec) or ("旋回_宇宙_通常時" in rec)


def apply_required_value_fallbacks(
    per_level: dict[int, dict[str, Any]], levels: list[int]
) -> None:
    """FALLBACKABLE_REQUIRED_KEYS の欠損を前 LV の値で補完する。

    補完するのは「その値以外の必須項目が揃っている」LV のみ。
    表の歯抜け（セル結合崩れ等）で1項目だけ落ちたケースを救済する。
    """
    last_values: dict[str, Any] = {}
    for lv in sorted(levels):
        rec = per_level.get(lv)
        if not isinstance(rec, dict):
            continue

        for key in FALLBACKABLE_REQUIRED_KEYS:
            if key in rec:
                last_values[key] = rec[key]
                continue
            if key not in last_values:
                continue

            required_without_key = BASE_REQUIRED - {key}
            if required_without_key.issubset(rec.keys()) and has_turn_value(rec):
                rec[key] = last_values[key]


def filter_complete_records(
    per_level: dict[int, dict[str, Any]]
) -> dict[int, dict[str, Any]]:
    """必須フィールドと旋回値が揃った LV のレコードだけを残す。"""
    return {
        lv: rec
        for lv, rec in per_level.items()
        if BASE_REQUIRED.issubset(rec.keys()) and has_turn_value(rec)
    }


def extract_source_rows(
    html: str,
) -> tuple[list[int], dict[str, tuple[str, list[str | None]]]]:
    """取得元抜粋用に、正規キーごとの表の行（行見出し原文, LV 別セル原文）を返す。

    ステータス表とパーツスロット表のみが対象。行と正規キーの対応は
    build_base_records / apply_parts_slots と同じ規則に従い、同じキーの行が
    複数ある場合は解析時と同様に後の行（パーツスロット表を含む）で上書きする。
    """
    soup = BeautifulSoup(html, "lxml")
    _, table = find_detail_table(soup)
    if not table:
        return [], {}
    levels = levels_from_table(table)
    rows: dict[str, tuple[str, list[str | None]]] = {}
    if not levels:
        return levels, rows
    for tr in table.find_all("tr"):
        th = tr.find("th")
        if not th:
            continue
        row_name = clean_text(th.get_text(" "))
        key_name = FIELD_MAP.get(row_name) or FIELD_MAP.get(
            normalize_row_label(row_name)
        )
        if key_name:
            rows[key_name] = (row_name, expand_cells(tr.find_all("td"), len(levels)))
    parts_table = find_parts_slot_table(soup)
    if parts_table:
        for tr in parts_table.find_all("tr"):
            th = tr.find("th")
            if not th:
                continue
            row_name = clean_text(th.get_text(" "))
            key_name = PARTS_SLOT_ROWS.get(row_name)
            if key_name:
                cells = expand_cells(tr.find_all("td"), len(levels))
                rows[key_name] = (row_name, cells)
    return levels, rows


def parse_details(
    html: str, *, include_incomplete: bool = False
) -> dict[int, dict[str, Any]]:
    """詳細ページ HTML から LV ごとの正規化済みレコードを抽出する。

    適用順序の依存関係はモジュール docstring を参照。
    include_incomplete は監査用。欠損値を確認するため不完全なLVも残す。
    """
    soup = BeautifulSoup(html, "lxml")
    name = extract_title(soup)

    tbl_div, table = find_detail_table(soup)
    if not table:
        raise ValueError("機体テーブルが見つかりませんでした")

    levels = levels_from_table(table)
    if not levels:
        raise ValueError("LV 見出しが検出できませんでした")

    per_level = build_base_records(table, name, levels)
    apply_parts_slots(soup, per_level, levels)
    apply_attr(per_level, levels, infer_attr_from_table_div(tbl_div))
    apply_deployment_and_env(soup, per_level, levels)
    apply_deployment_fallbacks(per_level, levels)
    normalize_turn_values(per_level, levels)
    apply_required_value_fallbacks(per_level, levels)
    apply_fullst_fallback(per_level, levels, parse_fullst_by_ms_level(soup, levels))
    return per_level if include_incomplete else filter_complete_records(per_level)
