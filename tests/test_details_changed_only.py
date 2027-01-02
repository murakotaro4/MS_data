import json
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

import ms_data.scraping.scrape_msdata as sm
from ms_data.core import paths
from ms_data.net.cache_http import CacheHTTP

from helpers import make_details_args, make_mock_http_client, read_json, write_json

# Minimal HTML (内容は parse_details では使わない。今回はスタブに置換する)
_SAMPLE_HTML = """
<html><head><title>テストMS</title></head>
<body>
  <div id="table_hanyou"><table><thead><tr><th></th><th>LV1</th></tr></thead>
  <tbody><tr><th>機体HP</th><td>10000</td></tr></tbody></table></div>
  <h2>コメント</h2>
  <div class="plugin-comment">初期コメント</div>
</body></html>
"""


def _resp(html: str, etag: str) -> httpx.Response:
    return httpx.Response(status_code=200, headers={"ETag": etag}, text=html)


def _stub_details_http(monkeypatch, handler) -> None:
    client = make_mock_http_client(handler)
    monkeypatch.setattr(sm, "get_client", lambda *_args, **_kwargs: client)
    monkeypatch.setattr(sm, "parse_details", lambda _text: {1: {"MS名": "Dummy_LV1"}})


def test_details_changed_only_skips_when_only_comments(monkeypatch, tmp_path: Path):
    # CacheHTTP の既定 root（cache/html）をリポジトリではなく tmp_path 配下に置く。
    monkeypatch.chdir(tmp_path)
    url = "https://example.test/ms/1"
    idx_path = tmp_path / "index.json"
    write_json(idx_path, [{"name": "Dummy", "url": url, "cost": 300, "属性": "汎用"}])

    responses = iter(
        [
            _resp(_SAMPLE_HTML, "A"),
            _resp(_SAMPLE_HTML.replace("初期コメント", "コメント更新"), "B"),
            _resp(_SAMPLE_HTML.replace("10000", "11000"), "C"),
        ]
    )
    _stub_details_http(monkeypatch, lambda _req: next(responses))

    out = tmp_path / "details.jsonl"
    detail_state = tmp_path / "detail_fetch_state.json"
    args = make_details_args(
        idx_path, out, detail_fetch_state_out=detail_state, changed_only=True
    )

    # Run 1: initial (should write 1 record)
    assert sm.cmd_details(args) == 0
    lines1 = out.read_text(encoding="utf-8").splitlines()
    assert len(lines1) == 1
    assert json.loads(lines1[0])["wiki_url"] == url

    # Run 2: only comments changed (should skip -> 0 records in new file)
    assert sm.cmd_details(args) == 0
    # File is overwritten each run; when skipped entirely, it will be empty
    assert out.read_text(encoding="utf-8").strip() == ""
    state2 = read_json(detail_state)
    assert state2["items"][url]["http_status"] == 200
    assert state2["items"][url]["semantic_sha256"]

    # Run 3: status changed (should write again)
    assert sm.cmd_details(args) == 0
    assert len(out.read_text(encoding="utf-8").splitlines()) == 1


def test_cmd_details_records_current_fetch_failure(monkeypatch, tmp_path: Path):
    url = "https://example.test/ms/failed"
    idx_path = tmp_path / "index.json"
    write_json(idx_path, [{"name": "Failed", "url": url, "cost": 300, "属性": "汎用"}])
    detail_state = tmp_path / "detail_fetch_state.json"

    class FailingCache:
        stats = {"network_requests": 0}

        def __init__(self, *_args, **_kwargs):
            pass

        def get(self, _url: str):
            raise RuntimeError("timeout")

    monkeypatch.setattr(sm, "get_client", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(sm, "CacheHTTP", FailingCache)

    args = make_details_args(
        idx_path, tmp_path / "details.jsonl", detail_fetch_state_out=detail_state
    )
    assert sm.cmd_details(args) == 0
    state = read_json(detail_state)
    assert state["run_started_at"]
    assert state["items"][url]["ok"] is False
    assert state["items"][url]["attempted_at"]
    assert state["items"][url]["error"] == "timeout"
    assert "fetched_at" not in state["items"][url]


def _run_details(
    *urls: str, changed_only: bool = False
) -> dict[str, dict[str, object]]:
    write_json(Path("index.json"), [{"url": u, "name": "テスト機"} for u in urls])
    args = ["details", "--in", "index.json", "--no-network"]
    if changed_only:
        args.append("--changed-only")
    assert sm.main(args) == 0
    return read_json(paths.DETAIL_FETCH_STATE_JSON)["items"]


def test_repeated_parse_failure_by_url_and_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    url, other = "https://example.test/ms/1", "https://example.test/ms/2"
    monkeypatch.setattr(sm, "get_client", object)
    monkeypatch.setattr(CacheHTTP, "get", Mock(return_value=("", {"http_status": 200})))
    parse = Mock(return_value={})
    monkeypatch.setattr(sm, "parse_details", parse)

    first = _run_details(url, url)[url]
    assert first["ok"] is True and first["parse_status"] == "failed"
    assert "repeated_parse_failure" not in first

    parse.side_effect = ValueError("parse")
    second = _run_details(url, other)
    assert second[url]["ok"] is False and second[url]["failure_stage"] == "parse_failed"
    assert second[url].get("repeated_parse_failure") is True
    assert "repeated_parse_failure" not in second[other]

    parse.side_effect = None
    third = _run_details(url, other)
    assert third[url].get("repeated_parse_failure") is True
    assert third[other].get("repeated_parse_failure") is True

    fourth = _run_details(url)
    assert fourth[url].get("repeated_parse_failure") is True
    assert fourth[other] == third[other]


@pytest.mark.parametrize("outcome", ["fetch_failed", "skipped", "parsed"])
def test_repeated_parse_failure_resets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outcome: str
) -> None:
    monkeypatch.chdir(tmp_path)
    url = "https://example.test/ms/1"
    previous = {"ok": True, "parse_status": "failed", "repeated_parse_failure": True}
    write_json(paths.DETAIL_FETCH_STATE_JSON, {"items": {url: previous}})
    monkeypatch.setattr(sm, "get_client", object)
    fetch = Mock(return_value=("", {"http_status": 200}))
    if outcome == "fetch_failed":
        fetch.side_effect = TimeoutError()
    monkeypatch.setattr(CacheHTTP, "get", fetch)
    parse = Mock(return_value={1: {"MS名": "テスト機_LV1"}})
    monkeypatch.setattr(sm, "parse_details", parse)

    current = _run_details(url, changed_only=outcome == "skipped")[url]
    assert current.get("parse_status", current.get("failure_stage")) == outcome
    assert "repeated_parse_failure" not in current

    fetch.side_effect = None
    parse.return_value = {}
    next_failure = _run_details(url)[url]
    assert next_failure["parse_status"] == "failed"
    assert "repeated_parse_failure" not in next_failure


def test_changed_only_with_two_urls(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    url1, url2 = "https://example.test/ms/1", "https://example.test/ms/2"
    idx_path = tmp_path / "index.json"
    write_json(
        idx_path,
        [
            {"name": "A", "url": url1, "cost": 300, "属性": "汎用"},
            {"name": "B", "url": url2, "cost": 400, "属性": "強襲"},
        ],
    )

    only_comment = _SAMPLE_HTML.replace("初期コメント", "コメント更新")
    changed = _SAMPLE_HTML.replace("10000", "11000")
    seq = [
        # 1st round: url1->200(base), url2->200(base)
        (url1, _resp(_SAMPLE_HTML, "A1")),
        (url2, _resp(_SAMPLE_HTML, "A2")),
        # 2nd round: url1->200(only_comment), url2->200(changed)
        (url1, _resp(only_comment, "B1")),
        (url2, _resp(changed, "B2")),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        for i, (u, resp) in enumerate(seq):
            if u == url:
                seq.pop(i)
                return resp
        return _resp(_SAMPLE_HTML, "Z")

    _stub_details_http(monkeypatch, handler)
    out = tmp_path / "details.jsonl"
    args = make_details_args(
        idx_path,
        out,
        detail_fetch_state_out=tmp_path / "detail_fetch_state.json",
        changed_only=True,
    )

    # Run 1: both write -> 2 records
    assert sm.cmd_details(args) == 0
    assert len(out.read_text(encoding="utf-8").splitlines()) == 2

    # Run 2: only url2 changed -> 1 record
    assert sm.cmd_details(args) == 0
    assert len(out.read_text(encoding="utf-8").splitlines()) == 1
