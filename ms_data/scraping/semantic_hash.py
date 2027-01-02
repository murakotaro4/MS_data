"""atwiki 機体ページのセマンティックハッシュ計算。

コメント欄・掲示板・フッター・スクリプト等のノイズを除外し、
タイトル・ステータステーブル・パーツスロット・強化リスト・
出撃可否/環境適正の固定 ID だけから SHA-256 を算出する。

`ms_data.net.cache_http.CacheHTTP(semantic_hash=semantic_sha256)` へ渡して使う。
"""

from __future__ import annotations

import hashlib
import re
import sys
from typing import Any

from bs4 import BeautifulSoup, Comment

_ID_RE_TABLE = re.compile(r"^table_(kyoushu|hanyou|sien)$")
_RE_LV = re.compile(r"LV\d+", re.IGNORECASE)
_RE_SORTIE = re.compile(r"^label_sortie_([GSn])_([GSn])$")
_RE_ENV = re.compile(r"^label_env_([Gn])_([Sn])(?:_([Wn]))?$")
_RE_NOISE_IDENT = re.compile(
    r"comment|plugin[_-]?comment|bbs|lastmod|recent|counter|sns|social|tweet|footer|foot"
)


def _decompose_if_noise(tag: Any, *, text_markers: bool = False) -> None:
    """コメント・掲示板・SNS 等のノイズ要素を DOM から除去する。"""
    if tag is None or not hasattr(tag, "get_text") or not hasattr(tag, "get"):
        return
    # 親ノイズの分解で破棄された子Tagが走査リストに残ることがある。
    if tag.decomposed:
        return
    txt = ""
    try:
        txt = tag.get_text(" ")
    except Exception as exc:
        print(f"warning: failed to read semantic tag text: {exc}", file=sys.stderr)
    try:
        cls = tag.get("class", []) or []
    except Exception as exc:
        print(
            f"warning: failed to read semantic tag classes: {exc}",
            file=sys.stderr,
        )
        cls = []
    try:
        ident = ((tag.get("id") or "") + " " + " ".join(cls)).lower()
    except Exception as exc:
        print(
            f"warning: failed to build semantic tag identifier: {exc}",
            file=sys.stderr,
        )
        ident = ""
    if _RE_NOISE_IDENT.search(ident) or (
        text_markers and txt and ("コメント" in txt or "掲示板" in txt)
    ):
        tag.decompose()


def extract_semantic_text(html: str) -> str:
    """ステータス本体のみを抽出し、空白を正規化したテキストを返す。

    - コメント/掲示板/スクリプト等は除去
    - ステータステーブル、パーツスロット、強化リスト、出撃/環境適正のIDを含める
    """
    soup = BeautifulSoup(html, "lxml")

    # 1) ノイズの除去: script/style/コメントノード
    for tag in soup(["script", "style"]):
        tag.decompose()
    for c in soup.find_all(string=lambda s: isinstance(s, Comment)):
        c.extract()

    # 2) コメント/掲示板ブロックの除去（見出し以降など）
    for h in soup.find_all(["h2", "h3", "h4"]):
        t = (h.get_text(" ") or "").strip()
        if "コメント" in t or "掲示板" in t:
            # 次の同格見出し手前までを除去
            cur = h
            while True:
                nxt = cur.find_next_sibling()
                if not nxt or (getattr(nxt, "name", "").startswith("h")):
                    break
                _decompose_if_noise(nxt, text_markers=True)
                cur = nxt
            # 見出し自身も除去
            h.decompose()

    for tag in list(soup.find_all(True)):
        _decompose_if_noise(tag)

    parts: list[str] = []

    # タイトル
    if soup.title and soup.title.get_text():
        parts.append(soup.title.get_text(" ").strip())

    # ステータステーブル（優先: div#table_* 配下）
    table = None
    tbl_div = soup.find(id=_ID_RE_TABLE)
    if tbl_div:
        table = tbl_div.find("table")
    if not table:
        for t in soup.find_all("table"):
            if t.find(string=_RE_LV):
                table = t
                break
    if table:
        parts.append(table.get_text(" ", strip=True))

    # パーツスロット表
    for h3 in soup.find_all("h3"):
        if "パーツスロット" in (h3.get_text(" ") or ""):
            t = h3.find_next_sibling("table")
            if t:
                parts.append(t.get_text(" ", strip=True))
            break

    # 強化リスト情報表
    header = None
    for hx in soup.find_all(["h2", "h3"]):
        if "強化リスト情報" in (hx.get_text(" ") or ""):
            header = hx
            break
    if header:
        t = header.find_next("table")
        if t:
            parts.append(t.get_text(" ", strip=True))

    # 出撃/環境適正の固定ID（ID自体が情報を持つためID文字列を含める）
    lab_sortie = soup.find(id=_RE_SORTIE)
    if lab_sortie and lab_sortie.get("id"):
        parts.append(lab_sortie.get("id"))
    lab_env = soup.find(id=_RE_ENV)
    if lab_env and lab_env.get("id"):
        parts.append(lab_env.get("id"))

    # 連結して空白を正規化
    text = " \n ".join([p for p in parts if p])
    text = re.sub(r"\s+", " ", text).strip()
    return text


def semantic_sha256(html: str) -> str:
    """atwiki ページ HTML のセマンティックハッシュ（SHA-256 hex）を返す。"""
    text = extract_semantic_text(html)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
