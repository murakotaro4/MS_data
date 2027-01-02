#!/usr/bin/env python3
"""
HTTP 取得のキャッシュ層（ETag/Last-Modified + TTL）。

役割
- URLごとに HTML とメタ情報（etag/last_modified/sha256 など）を保存
- TTL内はキャッシュヒット、TTL超過時は条件付きGET（304で不更新）
- 強制更新/オフラインモード対応
- ネットワーク取得の統計（stats）とレート制限（min_interval_seconds）

使用側は httpx.Client を渡す。保存先は `cache/html/` を既定とする。
注意: atwiki は ETag/Last-Modified を返さない（2026-06 実測）ため、
条件付きGETは送るが 304 は期待できない。負荷軽減は取得対象の絞り込みで行う。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import sys
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx

from ms_data.core import paths

SemanticHashFn = Callable[[str], str]


@dataclass
class CacheConfig:
    root: Path = paths.HTML_CACHE_DIR
    ttl_seconds: int = 7 * 24 * 3600  # 7日
    no_network: bool = False
    force: bool = False
    # ネットワーク取得の最小間隔（秒）。キャッシュヒット時は待機しない。
    min_interval_seconds: float = 0.0


# 一過性とみなして再試行する HTTP ステータス。
# 403 は Cloudflare のチャレンジ応答（恒久的な拒否でなく時間をおけば通ることがある）。
RETRYABLE_STATUS = frozenset({403, 429, 500, 502, 503, 504})


# 直接取得がこのステータスで終わったときだけ代替経路（Browser Rendering）を使う。
FALLBACK_STATUS = frozenset({403})


class HtmlFallback(Protocol):
    """直接取得が拒否された URL の HTML を別経路で取得する（失敗時は例外）。

    stats は取得統計に写す累計値（成功ページ数・使用時間・上限による見送り数など）。
    """

    stats: dict[str, int]

    def fetch(self, url: str) -> str: ...


def new_fetch_stats() -> dict[str, int]:
    return {
        "network_requests": 0,
        "status_200": 0,
        "status_304": 0,
        "failures": 0,
        "body_bytes": 0,
        "cache_hits": 0,
    }


def _slugify(text: str) -> str:
    text = text.strip().lower()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    text = re.sub(r"-+", "-", text).strip("-")
    return text or "page"


def url_to_slug(url: str) -> str:
    """URL から保存用の slug を作る。末尾に短いハッシュを付けて衝突回避。"""
    p = urllib.parse.urlparse(url)
    base = _slugify(Path(p.path).name or p.netloc)
    h = hashlib.sha256(url.encode("utf-8")).hexdigest()[:10]
    return f"{base}-{h}"


def _now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


class CacheHTTP:
    def __init__(
        self,
        client: httpx.Client,
        config: CacheConfig | None = None,
        *,
        semantic_hash: SemanticHashFn,
        fallback: HtmlFallback | None = None,
    ) -> None:
        if not callable(semantic_hash):
            raise TypeError("semantic_hash must be callable")
        self.client = client
        self.cfg = config or CacheConfig()
        self.semantic_hash = semantic_hash
        # 直接取得が FALLBACK_STATUS で終わったときに使う代替経路（None なら無効）
        self.fallback = fallback
        self.cfg.root.mkdir(parents=True, exist_ok=True)
        self.stats = new_fetch_stats()
        self._last_request_monotonic: float | None = None

    def _wait_rate_limit(self) -> None:
        if self.cfg.min_interval_seconds <= 0:
            return
        now = time.monotonic()
        if self._last_request_monotonic is not None:
            wait = self.cfg.min_interval_seconds - (now - self._last_request_monotonic)
            if wait > 0:
                time.sleep(wait)

    def _request(self, url: str, headers: dict[str, str]) -> httpx.Response:
        self._wait_rate_limit()
        self.stats["network_requests"] += 1
        self._last_request_monotonic = time.monotonic()
        try:
            return self.client.get(url, headers=headers)
        except Exception:
            self.stats["failures"] += 1
            raise

    def _request_with_retry(
        self,
        url: str,
        headers: dict[str, str],
        retries: int,
        retry_wait_seconds: float,
    ) -> httpx.Response:
        """一過性の失敗（通信例外・RETRYABLE_STATUS）を最大 retries 回まで再試行する。

        待機は試行ごとに retry_wait_seconds × 試行回数（線形バックオフ）。
        失敗した試行は都度 stats["failures"] に数える。再試行を使い切った場合、
        通信例外はそのまま送出し、ステータス異常は最後の応答を返す
        （呼び出し側の raise_for_status に委ねる）。
        """
        attempt = 0
        while True:
            try:
                r = self._request(url, headers)
            except Exception as exc:
                if attempt >= retries:
                    raise
                reason = type(exc).__name__
            else:
                if r.status_code not in RETRYABLE_STATUS or attempt >= retries:
                    return r
                self.stats["failures"] += 1
                reason = f"HTTP {r.status_code}"
            attempt += 1
            wait = retry_wait_seconds * attempt
            print(
                f"warning: fetch failed ({reason}); retry {attempt}/{retries} "
                f"in {wait:g}s: {url}",
                file=sys.stderr,
            )
            if wait > 0:
                time.sleep(wait)

    def _paths(self, url: str) -> tuple[Path, Path]:
        slug = url_to_slug(url)
        html = self.cfg.root / f"{slug}.html"
        meta = self.cfg.root / f"{slug}.meta.json"
        return html, meta

    @staticmethod
    def _sha256_text(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    @staticmethod
    def _read_meta(p: Path) -> dict:
        if not p.exists():
            return {}
        try:
            meta = json.loads(p.read_text(encoding="utf-8"))
        except FileNotFoundError:
            # exists() 後に削除された場合も通常のキャッシュミスとして扱う。
            return {}
        except Exception as exc:
            print(f"warning: failed to read cache metadata {p}: {exc}", file=sys.stderr)
            return {}
        if not isinstance(meta, dict):
            # null / 配列など、JSON としては読めてもメタ情報の形でない場合。
            # 呼び出し側は dict 前提（meta.get）のため、キャッシュミスに倒す。
            print(
                f"warning: cache metadata is not an object {p}: "
                f"{type(meta).__name__}",
                file=sys.stderr,
            )
            return {}
        return meta

    @staticmethod
    def _write_meta(p: Path, meta: dict) -> None:
        p.write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    def _is_ttl_ok(self, meta: dict, now: dt.datetime) -> bool:
        """前回取得時刻が TTL 内かを判定する（時刻が読めない場合は失効扱い）。"""
        if not meta.get("fetched_at"):
            return False
        try:
            fetched_at = dt.datetime.fromisoformat(meta["fetched_at"])
            return (now - fetched_at).total_seconds() < self.cfg.ttl_seconds
        except Exception as exc:
            print(f"warning: invalid cache fetched_at: {exc}", file=sys.stderr)
            return False

    def _serve_from_cache(
        self, html_path: Path, meta_path: Path, meta: dict
    ) -> tuple[str, dict]:
        """キャッシュ済み HTML を返す（ネットワークなし）。

        semantic_changed は「ネットワーク取得していない」ため原則 False。
        ただし保存済み HTML が変わっていた（content_sha256 不一致）場合は
        セマンティックハッシュを再計算し、前回値があり差があれば True。
        初回（prev_sem なし）は False に倒す。
        last_semantic_change_at はネットワーク経路でのみ更新する（ここでは
        読み取りのみ）。semantic_sha256 が欠落していた場合の書き戻しは行う。
        """
        self.stats["cache_hits"] += 1
        text = html_path.read_text(encoding="utf-8")
        content_sha = self._sha256_text(text)
        if meta.get("semantic_sha256") and meta.get("content_sha256") == content_sha:
            # 内容が前回保存時と同一なら、セマンティックハッシュの再計算を
            # 省略してそのまま返す。
            # トレードオフ: 抽出アルゴリズム変更は TTL 失効か次回 200 取得まで
            # 保存済み semantic_sha256 に反映されない（その時点で旧値と不一致
            # になり semantic_changed=True として保守的に再処理される）
            meta["semantic_changed"] = False
            return text, meta
        meta["content_sha256"] = content_sha
        # 注入された semantic_hash で本体の変化を検出してメタに反映する
        prev_sem = meta.get("semantic_sha256")
        cur_sem = self.semantic_hash(text)
        meta["semantic_sha256"] = cur_sem
        meta["semantic_changed"] = bool(prev_sem) and (prev_sem != cur_sem)
        try:
            self._write_meta(meta_path, meta)
        except Exception as exc:
            print(
                f"warning: failed to update cache metadata {meta_path}: {exc}",
                file=sys.stderr,
            )
        return text, meta

    def _serve_not_modified(
        self,
        url: str,
        html_path: Path,
        meta_path: Path,
        meta: dict,
        now: dt.datetime,
    ) -> tuple[str, dict]:
        """304 応答: 既存 HTML を使い、メタ情報のみ更新して返す。

        semantic_changed は保存済みハッシュとの単純比較（初回でも prev=None と
        cur の比較で True になり得る点が _serve_from_cache と異なる。
        ネットワークで「未変更」を確認済みのため、差があれば抽出アルゴリズム
        変更等の正当な差分として扱う）。
        """
        self.stats["status_304"] += 1
        text = html_path.read_text(encoding="utf-8")
        prev_sem = meta.get("semantic_sha256")
        cur_sem = self.semantic_hash(text)
        semantic_changed = prev_sem != cur_sem
        meta.update(
            {
                "url": url,
                "fetched_at": now.isoformat(),
                "http_status": 304,
                "content_sha256": self._sha256_text(text),
                "size": len(text.encode("utf-8")),
                "semantic_sha256": cur_sem,
                "semantic_changed": semantic_changed,
                "last_semantic_change_at": (
                    now.isoformat()
                    if semantic_changed
                    else meta.get("last_semantic_change_at")
                ),
            }
        )
        self._write_meta(meta_path, meta)
        return text, meta

    def _store_response(
        self,
        url: str,
        r: httpx.Response,
        html_path: Path,
        meta_path: Path,
        meta: dict,
        now: dt.datetime,
    ) -> tuple[str, dict]:
        """200 応答: 取得本文を保存し、メタ情報を作り直して返す。"""
        self.stats["body_bytes"] += len(r.content)
        return self._store_text(
            url,
            r.text,
            html_path,
            meta_path,
            meta,
            now,
            http_status=r.status_code,
            etag=r.headers.get("ETag"),
            last_modified=r.headers.get("Last-Modified"),
        )

    def _store_text(
        self,
        url: str,
        text: str,
        html_path: Path,
        meta_path: Path,
        meta: dict,
        now: dt.datetime,
        *,
        http_status: int,
        etag: str | None,
        last_modified: str | None,
        fetched_via: str | None = None,
    ) -> tuple[str, dict]:
        """取得本文を保存し、メタ情報を作り直して返す（status_200 として数える）。"""
        self.stats["status_200"] += 1
        cur_sem = self.semantic_hash(text)
        prev_sem = meta.get("semantic_sha256")
        semantic_changed = prev_sem != cur_sem
        meta_new = {
            "url": url,
            "fetched_at": now.isoformat(),
            "http_status": http_status,
            "etag": etag,
            "last_modified": last_modified,
            "content_sha256": self._sha256_text(text),
            "size": len(text.encode("utf-8")),
            "semantic_sha256": cur_sem,
            "semantic_changed": semantic_changed,
            "last_semantic_change_at": (
                now.isoformat()
                if semantic_changed
                else meta.get("last_semantic_change_at")
            ),
        }
        if fetched_via:
            meta_new["fetched_via"] = fetched_via
        html_path.write_text(text, encoding="utf-8")
        self._write_meta(meta_path, meta_new)
        return text, meta_new

    def get(
        self, url: str, *, retries: int = 0, retry_wait_seconds: float = 0.0
    ) -> tuple[str, dict]:
        """キャッシュ対応のGET。戻り値は (text, meta)。

        retries > 0 のとき、一過性の失敗（通信例外・RETRYABLE_STATUS）を
        その回数まで再試行する（既定 0 = 再試行なし）。

        経路は3つ:
        1. キャッシュ供給（オフライン or TTL内）: _serve_from_cache
        2. 条件付きGET → 304: _serve_not_modified
        3. 条件付きGET → 200: _store_response

        meta には最低限以下を含める:
          - url, fetched_at (ISO8601 UTC), http_status
          - etag, last_modified (あれば)
          - content_sha256, size
          - semantic_sha256, last_semantic_change_at, semantic_changed（追加）
        """
        html_path, meta_path = self._paths(url)
        meta = self._read_meta(meta_path)
        now = _now_utc()
        ttl_ok = self._is_ttl_ok(meta, now)

        # オフライン or TTL内: キャッシュ優先（force は TTL 判定を無視）
        if (
            self.cfg.no_network or (ttl_ok and not self.cfg.force)
        ) and html_path.exists():
            return self._serve_from_cache(html_path, meta_path, meta)

        if self.cfg.no_network and not html_path.exists():
            raise RuntimeError("no-network かつキャッシュ未存在のため取得不可: " + url)

        # 条件付きGET（atwiki は ETag/Last-Modified 非対応のため 304 は期待できない）
        headers: dict[str, str] = {}
        if not self.cfg.force:
            if et := meta.get("etag"):
                headers["If-None-Match"] = et
            if lm := meta.get("last_modified"):
                headers["If-Modified-Since"] = lm

        r = self._request_with_retry(url, headers, retries, retry_wait_seconds)
        if r.status_code == 304 and not html_path.exists():
            # requests 系クライアントは 3xx で raise_for_status が例外を出さないため、
            # 空ボディを 200 としてキャッシュしてしまう前に明示的に失敗させる
            self.stats["failures"] += 1
            raise RuntimeError("304 応答だがキャッシュHTMLが存在しない: " + url)
        if r.status_code == 304 and html_path.exists():
            return self._serve_not_modified(url, html_path, meta_path, meta, now)

        if r.status_code in FALLBACK_STATUS and self.fallback is not None:
            return self._fetch_via_fallback(
                url, r.status_code, html_path, meta_path, meta, now
            )

        try:
            r.raise_for_status()
        except Exception:
            self.stats["failures"] += 1
            raise
        return self._store_response(url, r, html_path, meta_path, meta, now)

    def _fetch_via_fallback(
        self,
        url: str,
        direct_status: int,
        html_path: Path,
        meta_path: Path,
        meta: dict,
        now: dt.datetime,
    ) -> tuple[str, dict]:
        """直接取得が拒否された URL を代替経路で取り直す。

        直接取得の失敗は failures に数え、代替取得の成功は status_200 として
        数える（本文は直接取得と同じく cache/html に保存）。代替取得も失敗した
        場合は例外を送出する（例外メッセージに認証情報は含めない）。
        """
        assert self.fallback is not None
        self.stats["failures"] += 1
        print(
            f"warning: direct fetch returned HTTP {direct_status}; "
            f"retrying via browser rendering: {url}",
            file=sys.stderr,
        )
        try:
            text = self.fallback.fetch(url)
        finally:
            self.stats.update(self.fallback.stats)
        self.stats["body_bytes"] += len(text.encode("utf-8"))
        return self._store_text(
            url,
            text,
            html_path,
            meta_path,
            meta,
            now,
            http_status=200,
            etag=None,
            last_modified=None,
            fetched_via="browser_rendering",
        )
