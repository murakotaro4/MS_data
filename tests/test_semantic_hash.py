"""atwiki セマンティックハッシュ（ms_data.scraping.semantic_hash）のテスト。"""

from __future__ import annotations

from pathlib import Path

import pytest

from ms_data.scraping.semantic_hash import extract_semantic_text, semantic_sha256

_STATUS_HTML = """<html><head><title>テストMS</title></head><body>
<div id="table_hanyou"><table><tr><th>機体HP</th><td>10000</td></tr></table></div>
{noise}</body></html>"""
_NESTED_NOISE = """<div class="plugin-comment"><div id="recent">
<table><tr><th>LV1</th><td>ノイズ</td></tr></table>
<span>コメント</span></div></div>"""


@pytest.mark.parametrize(
    "noise",
    [
        _NESTED_NOISE,
        '<div id="bbs"><div><span>掲示板</span></div></div>',
        '<footer class="footer"><ul><li><a>リンク</a></li></ul></footer>',
    ],
)
def test_nested_noise_keeps_semantic_text_and_hash_without_warnings(
    noise: str, capsys: pytest.CaptureFixture[str]
) -> None:
    clean_html = _STATUS_HTML.format(noise="")
    noisy_html = _STATUS_HTML.format(noise=noise)

    assert extract_semantic_text(noisy_html) == extract_semantic_text(clean_html)
    assert extract_semantic_text(noisy_html) == "テストMS 機体HP 10000"
    assert semantic_sha256(noisy_html) == semantic_sha256(clean_html)
    # 既存のキャッシュ meta.json と互換を保つハッシュ値を維持する。
    assert semantic_sha256(noisy_html) == (
        "4c0afe71b307a50f3f6b4114efa701012872c6cb0e3b6a3723cb58283fd39f64"
    )
    assert capsys.readouterr().err == ""


def test_extract_semantic_text_keeps_status_table_when_outer_has_comment_text() -> None:
    html = """
    <html><head><title>テストMS</title></head>
    <body>
      <div id="wiki-body">
        <nav>目次 コメント欄</nav>
        <div id="table_hanyou">
          <table>
            <thead><tr><th></th><th>LV1</th></tr></thead>
            <tbody><tr><th>機体HP</th><td>10000</td></tr></tbody>
          </table>
        </div>
        <h2>コメント欄</h2>
        <div class="plugin-comment">コメントだけが変わる領域</div>
      </div>
    </body></html>
    """

    text = extract_semantic_text(html)

    assert "機体HP" in text
    assert "10000" in text
    assert "コメントだけが変わる領域" not in text


def test_extract_semantic_text_includes_slots_fullst_and_label_ids() -> None:
    html = """
    <html><head><title>完全MS</title><style>.x{}</style><script>1</script></head>
    <body>
      <!-- HTMLコメント -->
      <table><tr><th></th><th>LV1</th></tr><tr><th>機体HP</th><td>12000</td></tr></table>
      <h3>パーツスロット</h3>
      <table><tr><th>近距離</th><td>10</td></tr></table>
      <h2>強化リスト情報</h2>
      <table><tr><th>AD-PA</th><td>2200</td></tr></table>
      <div id="label_sortie_G_S"></div>
      <div id="label_env_G_n_W"></div>
    </body></html>
    """

    text = extract_semantic_text(html)

    assert text == (
        "完全MS LV1 機体HP 12000 近距離 10 AD-PA 2200 "
        "label_sortie_G_S label_env_G_n_W"
    )


def test_scrape_msdata_build_cache_injects_semantic_sha256(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import argparse

    import ms_data.scraping.scrape_msdata as sm

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sm, "get_client", lambda *a, **k: object())
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
    cache = sm._build_cache(argparse.Namespace(ttl="1d", no_network=True, force=False))
    assert cache.semantic_hash is semantic_sha256
