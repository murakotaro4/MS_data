import datetime as dt
from pathlib import Path

import httpx
import pytest

from ms_data.net.cache_http import CacheConfig, CacheHTTP
from ms_data.scraping.semantic_hash import semantic_sha256


def _resp(
    html: str,
    status: int = 200,
    etag: str | None = None,
    last_modified: str | None = None,
):
    headers = {}
    if etag:
        headers["ETag"] = etag
    if last_modified:
        headers["Last-Modified"] = last_modified
    return httpx.Response(status_code=status, headers=headers, text=html)


def test_conditional_get_304_updates_meta(tmp_path: Path):
    url = "https://example.test/page"

    # First 200, then 304
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return _resp(
                "<html><title>T</title><table><tr><th></th><th>LV1</th></tr><tr><th>機体HP</th><td>10000</td></tr></table></html>",
                status=200,
                etag="A",
                last_modified="X",
            )
        return _resp("", status=304)

    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport, follow_redirects=True)
    cache = CacheHTTP(
        client,
        CacheConfig(root=tmp_path, ttl_seconds=0),
        semantic_hash=semantic_sha256,
    )

    text1, meta1 = cache.get(url)
    assert meta1["http_status"] == 200
    assert meta1.get("etag") == "A"
    assert "semantic_sha256" in meta1

    text2, meta2 = cache.get(url)
    assert meta2["http_status"] == 304
    # 304でも semantic_* が維持/再計算される
    assert meta2["semantic_sha256"] == meta1["semantic_sha256"]
    assert meta2.get("semantic_changed") is False


def test_read_meta_missing_file_is_quiet_cache_miss(tmp_path: Path, capsys):
    missing = tmp_path / "missing.meta.json"

    assert CacheHTTP._read_meta(missing) == {}
    assert capsys.readouterr().err == ""


def test_read_meta_invalid_utf8_warns_and_falls_back(tmp_path: Path, capsys):
    broken = tmp_path / "broken.meta.json"
    broken.write_bytes(b"\xff")

    assert CacheHTTP._read_meta(broken) == {}
    assert "warning: failed to read cache metadata" in capsys.readouterr().err


@pytest.mark.parametrize("payload", ["null", "[]", '"text"', "123"])
def test_read_meta_non_object_json_warns_and_falls_back(
    tmp_path: Path, capsys, payload: str
):
    broken = tmp_path / "broken.meta.json"
    broken.write_text(payload, encoding="utf-8")

    assert CacheHTTP._read_meta(broken) == {}
    assert "warning: cache metadata is not an object" in capsys.readouterr().err


def test_get_recovers_from_non_object_meta(tmp_path: Path):
    """メタが dict でない JSON（null 等）でも落ちず、取り直してメタを作り直す。"""
    url = "https://example.test/page"
    client = httpx.Client(
        transport=httpx.MockTransport(lambda request: _resp("<html>new</html>"))
    )
    cache = CacheHTTP(
        client,
        CacheConfig(root=tmp_path, ttl_seconds=3600),
        semantic_hash=semantic_sha256,
    )
    html_path, meta_path = cache._paths(url)
    html_path.write_text("<html>old</html>", encoding="utf-8")
    meta_path.write_text("null", encoding="utf-8")

    text, meta = cache.get(url)

    assert text == "<html>new</html>"
    assert meta["http_status"] == 200
    assert CacheHTTP._read_meta(meta_path)["url"] == url


_STATUS_HTML = """<html><head><title>テストMS</title></head><body>
<div id="table_hanyou"><table><tr><th>機体HP</th><td>10000</td></tr></table></div>
{noise}</body></html>"""
_NESTED_NOISE = """<div class="plugin-comment"><div id="recent">
<table><tr><th>LV1</th><td>ノイズ</td></tr></table>
<span>コメント</span></div></div>"""


def test_cache_http_requires_callable_semantic_hash(tmp_path: Path) -> None:
    """semantic_hash を渡し忘れたり呼び出し不能な値を渡した場合に黙って通さない。"""
    client = httpx.Client(
        transport=httpx.MockTransport(lambda r: _resp("<html></html>"))
    )
    with pytest.raises(TypeError, match="semantic_hash"):
        CacheHTTP(client, CacheConfig(root=tmp_path))  # type: ignore[call-arg]
    with pytest.raises(TypeError, match="callable"):
        CacheHTTP(
            client,
            CacheConfig(root=tmp_path),
            semantic_hash=None,  # type: ignore[arg-type]
        )


def test_cache_http_uses_injected_semantic_hash(tmp_path: Path) -> None:
    """CacheHTTP は渡された semantic_hash 関数だけで本体変化を判定する。"""
    responses = iter(["v1:alpha", "v1:beta", "v2:beta"])
    client = httpx.Client(
        transport=httpx.MockTransport(lambda r: _resp(next(responses)))
    )
    cache = CacheHTTP(
        client,
        CacheConfig(root=tmp_path, ttl_seconds=0),
        semantic_hash=lambda text: text.split(":", 1)[0],
    )
    url = "https://example.test/custom-hash"
    _, meta1 = cache.get(url)
    _, meta2 = cache.get(url)
    _, meta3 = cache.get(url)

    assert meta1["semantic_sha256"] == "v1"
    assert meta1["semantic_changed"] is True
    assert meta2["semantic_sha256"] == "v1"
    assert meta2["semantic_changed"] is False
    assert meta3["semantic_sha256"] == "v2"
    assert meta3["semantic_changed"] is True


def test_nested_noise_change_is_ignored_but_content_change_is_detected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    html_base = _STATUS_HTML.format(noise=_NESTED_NOISE)
    html_noise_changed = html_base.replace("ノイズ", "新しいノイズ")
    html_content_changed = html_noise_changed.replace("10000", "11000")
    responses = iter([html_base, html_noise_changed, html_content_changed])

    def handler(request: httpx.Request) -> httpx.Response:
        return _resp(next(responses))

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        cache = CacheHTTP(
            client,
            CacheConfig(root=tmp_path, ttl_seconds=0),
            semantic_hash=semantic_sha256,
        )
        url = "https://example.test/nested-noise"
        text1, meta1 = cache.get(url)
        text2, meta2 = cache.get(url)
        text3, meta3 = cache.get(url)

    assert (text1, text2, text3) == (
        html_base,
        html_noise_changed,
        html_content_changed,
    )
    assert meta1["semantic_changed"] is True
    assert meta2["semantic_changed"] is False
    assert meta3["semantic_changed"] is True
    assert meta1["content_sha256"] != meta2["content_sha256"]
    assert meta1["semantic_sha256"] == meta2["semantic_sha256"]
    assert meta2["semantic_sha256"] != meta3["semantic_sha256"]
    assert meta1["last_semantic_change_at"] == meta2["last_semantic_change_at"]
    assert meta2["last_semantic_change_at"] != meta3["last_semantic_change_at"]
    assert cache.stats["network_requests"] == 3
    assert capsys.readouterr().err == ""


def test_semantic_hash_ignores_comments(tmp_path: Path):
    url = "https://example.test/page"

    html_base = """
    <html><head><title>テストMS</title></head>
    <body>
      <div id="table_hanyou">
        <table>
          <thead><tr><th></th><th>LV1</th></tr></thead>
          <tbody>
            <tr><th>HP</th><td>10000</td></tr>
          </tbody>
        </table>
      </div>
      <h2>コメント</h2>
      <div class="plugin-comment">初期コメント</div>
    </body></html>
    """
    html_only_comment_changed = html_base.replace("初期コメント", "別のコメントが追加")
    html_status_changed = html_base.replace("10000", "11000")

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return _resp(html_base, etag="A")
        elif calls["n"] == 2:
            return _resp(html_only_comment_changed, etag="B")
        else:
            return _resp(html_status_changed, etag="C")

    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport, follow_redirects=True)
    cache = CacheHTTP(
        client,
        CacheConfig(root=tmp_path, ttl_seconds=0),
        semantic_hash=semantic_sha256,
    )

    # 1st: initial fetch
    text, meta1 = cache.get(url)
    assert meta1["http_status"] == 200
    assert "semantic_sha256" in meta1
    assert meta1.get("semantic_changed") is True  # 初回は変更として扱う

    # 2nd: only comment changed
    text, meta2 = cache.get(url)
    assert meta2["http_status"] == 200
    assert meta2.get("semantic_changed") is False
    assert meta2["semantic_sha256"] == meta1["semantic_sha256"]

    # 3rd: status changed
    text, meta3 = cache.get(url)
    assert meta3["http_status"] == 200
    assert meta3.get("semantic_changed") is True
    assert meta3["semantic_sha256"] != meta2["semantic_sha256"]


# --- get() の各経路（キャッシュ供給・失敗系）---

_URL = "https://example.test/page"
_BODY = "<html><title>T</title><div id='table_hanyou'><table><tr><th>機体HP</th><td>1</td></tr></table></div></html>"


def _cache(tmp_path: Path, handler, **cfg) -> CacheHTTP:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return CacheHTTP(
        client,
        CacheConfig(root=tmp_path, **cfg),
        semantic_hash=semantic_sha256,
    )


def test_ttl_hit_serves_cache_without_network(tmp_path: Path):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return _resp(_BODY)

    cache = _cache(tmp_path, handler, ttl_seconds=3600)
    cache.get(_URL)
    text, meta = cache.get(_URL)

    assert calls["n"] == 1
    assert text == _BODY
    assert meta["semantic_changed"] is False
    assert cache.stats["cache_hits"] == 1


def test_force_ignores_ttl_and_conditional_headers(tmp_path: Path):
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.headers))
        return _resp(_BODY, etag="A")

    _cache(tmp_path, handler, ttl_seconds=3600).get(_URL)
    forced = _cache(tmp_path, handler, ttl_seconds=3600, force=True)
    forced.get(_URL)

    assert len(seen) == 2
    assert "if-none-match" not in seen[1]
    assert forced.stats["status_200"] == 1


def test_no_network_without_cache_raises(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("ネットワークに出てはならない")

    cache = _cache(tmp_path, handler, no_network=True)

    with pytest.raises(RuntimeError, match="no-network"):
        cache.get(_URL)


def test_serve_from_cache_detects_edited_html(tmp_path: Path):
    cache = _cache(tmp_path, lambda r: _resp(_BODY), ttl_seconds=3600)
    cache.get(_URL)
    html_path, _ = cache._paths(_URL)
    html_path.write_text(_BODY.replace(">1<", ">2<"), encoding="utf-8")

    _, meta = cache.get(_URL)

    assert meta["semantic_changed"] is True


def test_304_without_cached_html_fails(tmp_path: Path):
    cache = _cache(tmp_path, lambda r: _resp("", status=304))

    with pytest.raises(RuntimeError, match="304"):
        cache.get(_URL)
    assert cache.stats["failures"] == 1


def test_http_error_counts_failure(tmp_path: Path):
    cache = _cache(tmp_path, lambda r: _resp("x", status=500))

    with pytest.raises(httpx.HTTPStatusError):
        cache.get(_URL)
    assert cache.stats["failures"] == 1
    assert not cache._paths(_URL)[0].exists()


def test_transport_error_counts_failure(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    cache = _cache(tmp_path, handler)

    with pytest.raises(httpx.ConnectError):
        cache.get(_URL)
    assert cache.stats["network_requests"] == 1
    assert cache.stats["failures"] == 1


def _no_sleep(monkeypatch) -> list[float]:
    waits: list[float] = []
    monkeypatch.setattr("ms_data.net.cache_http.time.sleep", waits.append)
    return waits


def test_retry_recovers_from_transient_403(tmp_path: Path, monkeypatch, capsys):
    """Issue #402: 一過性の 403 は再試行で回復し、失敗した試行は failures に数える。"""
    waits = _no_sleep(monkeypatch)
    statuses = iter([403, 503, 200])
    cache = _cache(tmp_path, lambda r: _resp(_BODY, status=next(statuses)))

    text, meta = cache.get(_URL, retries=2, retry_wait_seconds=10.0)

    assert text == _BODY
    assert meta["http_status"] == 200
    assert cache.stats["network_requests"] == 3
    assert cache.stats["failures"] == 2
    assert cache.stats["status_200"] == 1
    assert waits == [10.0, 20.0]
    err = capsys.readouterr().err
    assert "HTTP 403" in err and "retry 2/2" in err


def test_retry_recovers_from_transport_error(tmp_path: Path, monkeypatch):
    _no_sleep(monkeypatch)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("boom")
        return _resp(_BODY)

    cache = _cache(tmp_path, handler)

    text, _meta = cache.get(_URL, retries=1)

    assert text == _BODY
    assert cache.stats["network_requests"] == 2
    assert cache.stats["failures"] == 1


def test_retry_exhausted_raises_last_error(tmp_path: Path, monkeypatch):
    waits = _no_sleep(monkeypatch)
    cache = _cache(tmp_path, lambda r: _resp("x", status=403))

    with pytest.raises(httpx.HTTPStatusError):
        cache.get(_URL, retries=2, retry_wait_seconds=1.0)
    assert cache.stats["network_requests"] == 3
    assert cache.stats["failures"] == 3
    assert waits == [1.0, 2.0]
    assert not cache._paths(_URL)[0].exists()


def test_retry_exhausted_transport_error_raises(tmp_path: Path, monkeypatch):
    _no_sleep(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    cache = _cache(tmp_path, handler)

    with pytest.raises(httpx.ConnectError):
        cache.get(_URL, retries=1)
    assert cache.stats["network_requests"] == 2
    assert cache.stats["failures"] == 2


def test_non_retryable_status_is_not_retried(tmp_path: Path, monkeypatch):
    waits = _no_sleep(monkeypatch)
    cache = _cache(tmp_path, lambda r: _resp("x", status=404))

    with pytest.raises(httpx.HTTPStatusError):
        cache.get(_URL, retries=2, retry_wait_seconds=1.0)
    assert cache.stats["network_requests"] == 1
    assert cache.stats["failures"] == 1
    assert waits == []


def test_invalid_fetched_at_is_expired_with_warning(tmp_path: Path, capsys):
    cache = _cache(tmp_path, lambda r: _resp(_BODY), ttl_seconds=3600)
    now = dt.datetime.now(dt.timezone.utc)

    assert cache._is_ttl_ok({}, now) is False
    assert cache._is_ttl_ok({"fetched_at": "not-a-date"}, now) is False
    assert "invalid cache fetched_at" in capsys.readouterr().err
