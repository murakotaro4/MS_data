"""機体の出撃可否・環境適正の解析と旋回側キーの補正。

- HTML からの解析: `parse_deployment` / `parse_env_suitability` / `apply_deployment_and_env`
- レコード単体の補完・補正: `infer_deployment_from_turn` / `normalize_turn_side`
- LV 辞書への一括適用: `apply_deployment_fallbacks` / `normalize_turn_values`

補完・補正（`infer_deployment_from_turn` / `normalize_turn_side`）は、
取得時（`detail_page.parse_details`）と正規化時（`update_msdata.normalize_record`）の
両方で適用する（スクレイプを経ない手動投入レコードも補完するため）。
"""

from __future__ import annotations

import re
from typing import Any

from bs4 import BeautifulSoup, Tag

from ms_data.core.labels import clean_text
from ms_data.scraping.text_values import symbol_to_bool

# 見出し直後のセクション本文として収集する近傍要素数の上限。
# atwiki の見出し直下は数要素（p/div/table 程度）で次セクションに移るため
# 6 要素で十分に本文を覆い、かつ無関係なセクションを巻き込まない。
_SECTION_SIBLING_LIMIT = 6

# 見出し直後から走査するテーブル数の上限（出撃可否表は先頭付近にしか無い）
_TABLE_SCAN_LIMIT = 3


def _section_text(h: Tag) -> str:
    """見出し h の直後に続く近傍要素のテキストを連結して返す。

    次の見出し（h*）に達するか _SECTION_SIBLING_LIMIT 個まで収集する。
    """
    parts: list[str] = []
    cur = h
    for _ in range(_SECTION_SIBLING_LIMIT):
        cur = cur.find_next_sibling()
        if not cur or getattr(cur, "name", "").startswith("h"):
            break
        parts.append(cur.get_text(" ") if hasattr(cur, "get_text") else str(cur))
    return clean_text(" \n ".join(parts))


def _scan_deployment_tables(h: Tag) -> tuple[bool | None, bool | None]:
    """見出し h の近傍テーブルから「地上 | ◯」「宇宙 | ×」形式の可否を読み取る。

    セルを順に見て「地上」「宇宙」を含むセルの直後のセルを可否記号として解釈する
    （表の構造上、ラベルセルの次に値セルが並ぶ前提）。最初に得られた値を優先する。
    """
    ground = None
    space = None
    seen = 0
    cur = h
    while seen < _TABLE_SCAN_LIMIT and cur:
        cur = cur.find_next_sibling()
        if not cur:
            break
        if cur.name != "table":
            continue
        seen += 1
        for tr in cur.find_all("tr"):
            cells = [
                clean_text(x.get_text(" "))
                for x in tr.find_all(["th", "td"])
                if clean_text(x.get_text(" "))
            ]
            if not cells:
                continue
            # 形式1: 地上 | ◯    宇宙 | ×
            for i, c in enumerate(cells):
                if "地上" in c and i + 1 < len(cells):
                    v = symbol_to_bool(cells[i + 1])
                    if v is not None:
                        ground = v if ground is None else ground
                if "宇宙" in c and i + 1 < len(cells):
                    v = symbol_to_bool(cells[i + 1])
                    if v is not None:
                        space = v if space is None else space
    return ground, space


def _find_deployment_headers(soup: BeautifulSoup) -> list[Tag]:
    """出撃可否・環境適正の記載がありそうな見出しを集める。"""
    headers: list[Tag] = []
    for hx in soup.find_all(["h2", "h3", "h4"]):
        txt = clean_text(hx.get_text(" "))
        if any(k in txt for k in ("出撃", "環境適正", "機体属性・出撃制限・環境適正")):
            headers.append(hx)
    return headers


def parse_deployment(soup: BeautifulSoup) -> dict[str, bool | None]:
    """出撃可否（地上/宇宙）を推定して返す。

    - 優先: atwiki 固有 ID label_sortie_{G|n}_{S|n}（G=地上可, S=宇宙可, n=不可）
    - 次点: 「〜出撃のみ」系の明示文
    - 次点: 記号/語（◯/×/可/不可/△）の行や表
    - 何も見つからなければ None
    """
    result: dict[str, bool | None] = {"出撃_地上可": None, "出撃_宇宙可": None}
    # 0) atwiki 固有のIDにエンコードされているケース: label_sortie_{G|n}_{S|n}
    lab = soup.find(id=re.compile(r"^label_sortie_([GSn])_([GSn])$"))
    if lab and hasattr(lab, "get"):
        m = re.match(r"label_sortie_([GSn])_([GSn])", lab.get("id", ""))
        if m:
            g, s = m.group(1), m.group(2)
            result["出撃_地上可"] = True if g == "G" else (False if g == "n" else None)
            result["出撃_宇宙可"] = True if s == "S" else (False if s == "n" else None)
            return result
    headers = _find_deployment_headers(soup)
    # 1) 明示文（のみ）
    for h in headers:
        txt = _section_text(h)
        t = txt.replace("：", ":")
        # 地上のみ/宇宙のみ
        if "地上" in t and "のみ" in t:
            result["出撃_地上可"], result["出撃_宇宙可"] = True, False
            return result
        if "宇宙" in t and "のみ" in t:
            result["出撃_地上可"], result["出撃_宇宙可"] = False, True
            return result
    # 2) 記号表記
    for h in headers:
        txt = _section_text(h)
        # パターン: 地上:◯ 宇宙:×
        m1 = re.search(r"地上\s*[:：]\s*([◎◯○〇△×不可可])", txt)
        m2 = re.search(r"宇宙\s*[:：]\s*([◎◯○〇△×不可可])", txt)
        gz = symbol_to_bool(m1.group(1)) if m1 else None
        uz = symbol_to_bool(m2.group(1)) if m2 else None
        if gz is not None or uz is not None:
            result["出撃_地上可"], result["出撃_宇宙可"] = gz, uz
            return result
        # テーブル走査
        tgz, tuz = _scan_deployment_tables(h)
        if tgz is not None or tuz is not None:
            result["出撃_地上可"], result["出撃_宇宙可"] = tgz, tuz
            return result
    return result


def parse_env_suitability(soup: BeautifulSoup) -> dict[str, bool]:
    """環境適正（地上/宇宙/水中）を抽出。見つからないものは False。

    優先: atwiki 固有ID label_env_{G|n}_{S|n}(_{W|n})
    フォールバック: 文言/表からの記号解釈（簡易）
    """
    result = {"環境適正_地上": False, "環境適正_宇宙": False, "環境適正_水中": False}
    # 1) 固有ID
    lab = soup.find(id=re.compile(r"^label_env_([Gn])_([Sn])(?:_([Wn]))?$"))
    if lab and hasattr(lab, "get"):
        m = re.match(r"label_env_([Gn])_([Sn])(?:_([Wn]))?", lab.get("id", ""))
        if m:
            g, s, w = m.group(1), m.group(2), m.group(3)
            result["環境適正_地上"] = g == "G"
            result["環境適正_宇宙"] = s == "S"
            result["環境適正_水中"] = (w == "W") if w is not None else False
            return result

    # 2) テキスト/表（簡易フォールバック）
    headers: list[Tag] = []
    for hx in soup.find_all(["h2", "h3", "h4"]):
        txt = clean_text(hx.get_text(" "))
        if "環境適正" in txt or "機体属性・出撃制限・環境適正" in txt:
            headers.append(hx)
    for h in headers:
        txt = _section_text(h)

        def find_bool(label: str, txt: str = txt) -> bool | None:
            m = re.search(label + r"\s*[:：]\s*([^\s]+)", txt)
            if m:
                return symbol_to_bool(m.group(1))
            return None

        gz = find_bool("地上")
        uz = find_bool("宇宙")
        wz = find_bool("水中")
        if gz is not None:
            result["環境適正_地上"] = bool(gz)
        if uz is not None:
            result["環境適正_宇宙"] = bool(uz)
        if wz is not None:
            result["環境適正_水中"] = bool(wz)
        if gz is not None or uz is not None or wz is not None:
            break
    return result


def apply_deployment_and_env(
    soup: BeautifulSoup, per_level: dict[int, dict[str, Any]], levels: list[int]
) -> None:
    """出撃可否と環境適正の推定結果を全 LV に併合する。"""
    dep = parse_deployment(soup)
    env = parse_env_suitability(soup)
    for lv in levels:
        for key, value in dep.items():
            if value is not None:
                per_level[lv][key] = value
        per_level[lv].update(env)


def infer_deployment_from_turn(rec: dict[str, Any]) -> None:
    """出撃可否が両方未設定の場合、旋回値がどちら側にあるかで推定する。

    旋回_地上_通常時 / 旋回_宇宙_通常時 はそれぞれ出撃可能な側にしか
    記載されないため、片側のみ存在する場合は出撃可否の根拠になる。
    """
    if "出撃_地上可" in rec or "出撃_宇宙可" in rec:
        return
    has_g = "旋回_地上_通常時" in rec
    has_s = "旋回_宇宙_通常時" in rec
    if has_g and has_s:
        rec["出撃_地上可"] = True
        rec["出撃_宇宙可"] = True
    elif has_g and not has_s:
        rec["出撃_地上可"] = True
        rec["出撃_宇宙可"] = False
    elif has_s and not has_g:
        rec["出撃_地上可"] = False
        rec["出撃_宇宙可"] = True


def normalize_turn_side(rec: dict[str, Any]) -> None:
    """片側出撃の機体で、誤った側に入った旋回値を正しい側のキーへ移し替える。

    wiki の表は出撃不可側の旋回列を持たないことがあり、抽出時に
    地上/宇宙の取り違えが起きるため、確定済みの出撃可否で補正する。
    """
    ground = rec.get("出撃_地上可")
    space = rec.get("出撃_宇宙可")
    if ground is False and space is True:
        if "旋回_宇宙_通常時" not in rec and "旋回_地上_通常時" in rec:
            rec["旋回_宇宙_通常時"] = rec.pop("旋回_地上_通常時")
        if "旋回_宇宙_変形時" not in rec and "旋回_地上_変形時" in rec:
            rec["旋回_宇宙_変形時"] = rec.pop("旋回_地上_変形時")
    if ground is True and space is False:
        if "旋回_地上_通常時" not in rec and "旋回_宇宙_通常時" in rec:
            rec["旋回_地上_通常時"] = rec.pop("旋回_宇宙_通常時")
        if "旋回_地上_変形時" not in rec and "旋回_宇宙_変形時" in rec:
            rec["旋回_地上_変形時"] = rec.pop("旋回_宇宙_変形時")


def apply_deployment_fallbacks(
    per_level: dict[int, dict[str, Any]], levels: list[int]
) -> None:
    """出撃可否が推定できなかった LV を、旋回値がどちら側にあるかで補完する。"""
    for lv in levels:
        infer_deployment_from_turn(per_level[lv])


def normalize_turn_values(
    per_level: dict[int, dict[str, Any]], levels: list[int]
) -> None:
    """全 LV に対し、片側出撃機体の旋回値を正しい側のキーへ移し替える。"""
    for lv in levels:
        normalize_turn_side(per_level[lv])
