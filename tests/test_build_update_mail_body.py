import json
from pathlib import Path

import pytest

from ms_data.reporting import build_update_mail_body

ROOT = Path(__file__).resolve().parents[1]


def test_build_update_mail_body_includes_report_summaries(tmp_path, monkeypatch):
    # Actions 上では GITHUB_REPOSITORY から詳細リンクが付き実行IDを省くため、外す。
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    diff = tmp_path / "diff.md"
    rollback = tmp_path / "rollback.md"
    overrides = tmp_path / "overrides.md"
    out = tmp_path / "mail.txt"
    diff.write_text(
        "## サマリ\n- レコード数: 1516 → 1517 | +1 -0 ~2\n", encoding="utf-8"
    )
    rollback.write_text(
        "## サマリ\n- protected_rollback: 0\n- numeric_decrease: 1\n"
        "- mixed_level_change: 2\n",
        encoding="utf-8",
    )
    overrides.write_text(
        "## サマリ\n- protected_by_override: 3\n- upstream_current: 4\n"
        "- source_changed: 2\n- review_due: 1\n- remove_due: 5\n",
        encoding="utf-8",
    )

    rc = build_update_mail_body.main(
        [
            "--report-date",
            "20260531",
            "--result",
            "マージ済み",
            "--changed",
            "true",
            "--source-run-id",
            "26709410162",
            "--release-url",
            "https://example.test/release",
            "--diff-path",
            str(diff),
            "--rollback-guard-path",
            str(rollback),
            "--official-overrides-audit-path",
            str(overrides),
            "--out",
            str(out),
        ]
    )

    assert rc == 0
    text = out.read_text(encoding="utf-8")
    assert "結果: マージ済み" in text
    assert "公開データの変更あり" in text
    assert "データ更新元の実行ID（source_run_id）: 26709410162" in text
    assert "- レコード数: 1516 → 1517 | +1 -0 ~2" in text
    assert "protected_rollback" not in text
    assert "数値低下の確認候補: 1項目" in text
    assert "数値低下だけでは誤りと確定できません。" in text
    assert "LV間で増減が混在する候補: 2組" in text
    assert "機体＋項目の組数" in text
    assert "補正値を維持した項目: 3項目" in text
    assert "取得元が補正値と一致した項目: 4項目" in text
    assert "補正の想定と異なる項目: 2項目" in text
    assert "登録補正の再確認期限到達: 1項目" in text
    assert "撤去判断期限の対象を除く" in text
    assert "登録補正の撤去判断期限到達: 5項目" in text
    assert "撤去完了数ではありません。" in text


def test_build_update_mail_body_keeps_all_large_diff_details(tmp_path):
    diff = tmp_path / "diff.md"
    out = tmp_path / "mail.txt"
    rows = [f"| LV{i} | HP | {10000 + i} | {11000 + i} |" for i in range(200)]
    diff.write_text(
        "\n".join(
            [
                "## サマリ",
                "- レコード数: 100 → 100 | +0 -0 ~200",
                "",
                "## 変更レコード一覧",
                "",
                "- 件数: 200",
                "",
                "### 大量更新",
                "| LV | 項目 | 変更前 | 変更後 |",
                "| --- | --- | --- | --- |",
                *rows,
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    rc = build_update_mail_body.main(
        [
            "--report-date",
            "20260601",
            "--result",
            "マージ済み",
            "--changed",
            "true",
            "--diff-path",
            str(diff),
            "--out",
            str(out),
        ]
    )

    assert rc == 0
    text = out.read_text(encoding="utf-8")
    assert "| LV0 | HP | 10000 | 11000 |" in text
    assert "| LV199 | HP | 10199 | 11199 |" in text
    assert "変更内容が多いため" not in text


def test_build_update_mail_body_matches_20260601_changed_report_contract(tmp_path):
    out = tmp_path / "mail.txt"

    rc = build_update_mail_body.main(
        [
            "--report-date",
            "20260601",
            "--result",
            "マージ済み",
            "--changed",
            "true",
            "--source-run-id",
            "26750333965",
            "--release-url",
            "https://example.test/release",
            "--diff-path",
            str(ROOT / "tests/fixtures/reports/diff_msdata_20260601.md"),
            "--rollback-guard-path",
            str(ROOT / "tests/fixtures/reports/rollback_guard_20260601.md"),
            "--official-overrides-audit-path",
            str(ROOT / "tests/fixtures/reports/official_overrides_audit_20260601.md"),
            "--out",
            str(out),
        ]
    )

    assert rc == 0
    text = out.read_text(encoding="utf-8")
    assert "## 差分サマリ" in text
    assert "- レコード数: 1644 → 1645 | +1 -0 ~14" in text
    assert "## 変更内容" in text
    assert "## 追加レコード一覧" in text
    assert "### ネロ" in text
    assert "| LV3 | 汎用 | 550 | 22000 |" in text
    assert "## 削除レコード一覧" not in text
    assert "## 変更レコード一覧" in text
    assert "### ガズアル" in text
    assert "| LV2 | HP | 18000 | 20000 |" in text
    assert "## 補正値の維持と期限" in text
    assert "期限到達なし" not in text


@pytest.mark.parametrize("repository", ["", "murakotaro4/MS_data"])
def test_build_update_mail_body_keeps_no_change_mail_operational_context(
    tmp_path, monkeypatch, repository
):
    if repository:
        monkeypatch.setenv("GITHUB_REPOSITORY", repository)
    else:
        monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    rollback = tmp_path / "rollback.md"
    overrides = tmp_path / "overrides.md"
    out = tmp_path / "mail.txt"
    rollback.write_text(
        "## サマリ\n- protected_rollback: 0\n- numeric_decrease: 0\n- mixed_level_change: 0\n",
        encoding="utf-8",
    )
    overrides.write_text(
        "## サマリ\n- 対象値: 0\n- review_due: 0\n- remove_due: 0\n",
        encoding="utf-8",
    )

    rc = build_update_mail_body.main(
        [
            "--report-date",
            "20260601",
            "--result",
            "成功（差分なし）",
            "--changed",
            "false",
            "--candidate-count",
            "0",
            "--fast-path",
            "true",
            "--age-coverage",
            "1.0",
            "--fallback-reason",
            "none",
            "--min-age-coverage",
            "0.95",
            "--run-id",
            "26700000000",
            "--rollback-guard-path",
            str(rollback),
            "--official-overrides-audit-path",
            str(overrides),
            "--out",
            str(out),
        ]
    )

    assert rc == 0
    text = out.read_text(encoding="utf-8")
    assert "結果: 成功（差分なし）" in text
    assert "公開データの変更なし" in text
    assert (
        "取得の概要: 再取得候補 0ページ（URL重複排除後の選定数）"
        "・一覧の更新経過時間読み取り率 100%・高速選定 有効"
    ) in text
    assert "全件取得" not in text
    assert "min_age_coverage" not in text.split("## 技術情報", 1)[-1]
    # 実行IDは詳細レポートのリンク先で分かるため、リンクがある場合だけ省く。
    link = f"詳細レポート: https://github.com/{repository}/actions/runs/26700000000"
    assert (link in text) is bool(repository)
    assert ("今回の実行ID（run_id）: 26700000000" in text) is not bool(repository)
    assert "## 変更内容" not in text
    # 期限到達・補正維持がない日は「補正値の維持と期限」を出さない（#352）。
    assert "## 補正値の維持と期限" not in text
    assert "期限到達なし" not in text


@pytest.mark.parametrize(
    ("quality", "warned"),
    [
        ({"index": {"age_coverage": 0.93, "min_age_coverage": 0.95}}, True),
        ({"index": {"age_coverage": 0.93, "min_age_coverage": 0.9}}, False),
        ({"index": {"age_coverage": 0.93}}, True),
        ("{broken", False),
        ([], False),
    ],
)
def test_merged_mail_reads_detection_context_from_quality_report(
    tmp_path, quality, warned
):
    quality_path = tmp_path / "atwiki_quality.json"
    quality_path.write_text(
        quality if isinstance(quality, str) else json.dumps(quality),
        encoding="utf-8",
    )
    out, subject = tmp_path / "mail.txt", tmp_path / "subject.txt"
    assert (
        build_update_mail_body.main(
            [
                "--report-date",
                "20261021",
                "--result",
                "マージ済み",
                "--changed",
                "true",
                "--atwiki-quality-path",
                str(quality_path),
                "--out",
                str(out),
                "--subject-out",
                str(subject),
            ]
        )
        == 0
    )
    text = out.read_text(encoding="utf-8")
    assert ("一覧の更新経過時間の読み取り率低下: 93%" in text) is warned
    if warned:
        assert subject.read_text(encoding="utf-8").startswith("【要対応】")


def _quality_mail(
    tmp_path: Path,
    quality: dict,
    *,
    result: str = "成功（差分なし）",
    changed: str = "false",
) -> tuple[str, str, str]:
    quality_path = tmp_path / "atwiki_quality.json"
    quality_path.write_text(json.dumps(quality), encoding="utf-8")
    rollback = tmp_path / "rollback.md"
    rollback.write_text(
        "## サマリ\n- protected_rollback: 0\n- numeric_decrease: 0\n- mixed_level_change: 0\n",
        encoding="utf-8",
    )
    out = tmp_path / "mail.txt"
    html = tmp_path / "mail.html"
    subject = tmp_path / "subject.txt"
    rc = build_update_mail_body.main(
        [
            "--report-date",
            "20261208",
            "--result",
            result,
            "--changed",
            changed,
            "--rollback-guard-path",
            str(rollback),
            "--atwiki-quality-path",
            str(quality_path),
            "--out",
            str(out),
            "--html-out",
            str(html),
            "--subject-out",
            str(subject),
        ]
    )
    assert rc == 0
    return (
        out.read_text(encoding="utf-8"),
        html.read_text(encoding="utf-8"),
        subject.read_text(encoding="utf-8"),
    )


def test_no_change_mail_flags_detail_fetch_failures_from_quality_report(tmp_path):
    # 2026-12-08 の実行: 567 ページ中 527 ページを代替取得の上限で取れなかった
    text, _, subject = _quality_mail(
        tmp_path,
        {
            "index": {"candidate_count": 567},
            "fetch": {
                "totals": {
                    "browser_rendering_pages": 40,
                    "browser_rendering_ms": 123456,
                    "browser_rendering_budget_skips": 527,
                }
            },
            "detail_fetch": {"attempted_url_count": 567, "failed_url_count": 527},
            "warnings": [
                {"id": "high_failure_rate"},
                {"id": "low_detail_record_ratio"},
            ],
        },
    )
    assert subject.startswith("【要対応】")
    assert "詳細ページの取得失敗 527/567ページ" in subject
    assert "### 詳細ページの取得失敗: 527/567ページ" in text
    assert "うち527ページは、代替取得" in text
    assert "要確認の項目なし" not in text
    assert "代替取得のブラウザ時間（browser_rendering_seconds）: 123.456秒" in text


def test_failure_rate_warning_without_counts_keeps_its_subject(tmp_path: Path) -> None:
    text, _, subject = _quality_mail(
        tmp_path, {"warnings": [{"id": "high_failure_rate"}]}
    )
    assert (
        subject.startswith("【要対応】") and "詳細ページの取得失敗率が高い" in subject
    )
    assert "解析失敗" not in text


def test_no_change_mail_lists_failures_below_threshold_without_attention(tmp_path):
    text, _, subject = _quality_mail(
        tmp_path,
        {"detail_fetch": {"attempted_url_count": 100, "failed_url_count": 3}},
    )
    assert subject.startswith("【変更なし】")
    assert "詳細ページの取得失敗（detail_fetch_failed）: 3/100ページ" in text
    assert "### 詳細ページの取得失敗" not in text


@pytest.mark.parametrize(
    ("result", "changed", "kind"),
    [
        ("成功（差分なし）", "false", "定期チェック"),
        ("部分保留", "true", "部分保留"),
        ("マージ済み", "true", "更新反映"),
    ],
)
def test_repeated_parse_failures_name_machines_in_both_formats(
    tmp_path: Path, result: str, changed: str, kind: str
) -> None:
    names = ["ファントムガンダム", "試験機<改>"]
    plain, rich, title = _quality_mail(
        tmp_path,
        {"detail_fetch": {"failed_url_count": 0, "repeated_parse_failures": names}},
        result=result,
        changed=changed,
    )
    assert title.startswith(f"【要対応】msData {kind}")
    assert "解析失敗" in title and "ファントムガンダム" in title
    for body in (plain, rich):
        assert "ファントムガンダム" in body
        assert "2回" in body and "次の対応" in body
        assert "要確認の項目なし" not in body
        assert "repeated_parse_failures" not in body
    assert "試験機<改>" in plain and "試験機&lt;改&gt;" in rich


def test_parse_exception_is_distinguished_from_http_failure(tmp_path: Path) -> None:
    plain, rich, title = _quality_mail(
        tmp_path,
        {
            "detail_fetch": {
                "attempted_url_count": 1,
                "failed_url_count": 1,
                "parse_exception_count": 1,
                "repeated_parse_failures": ["試験機"],
            },
            "warnings": [{"id": "high_failure_rate"}, {"id": "repeated_parse_failure"}],
        },
    )
    assert title.startswith("【要対応】") and "試験機" in title
    for body in (plain, rich):
        assert "ページは取得できました" in body
        assert "うち解析エラー1ページ" in body
        assert "取得できなかったページ" not in body
        assert "詳細ページの取得失敗" not in body


@pytest.mark.parametrize("repeated", [[], None, "機体名", [None, "  "]])
def test_low_record_ratio_alone_does_not_trigger_parse_alert(
    tmp_path: Path, repeated: object
) -> None:
    plain, rich, title = _quality_mail(
        tmp_path,
        {
            "detail_fetch": {"repeated_parse_failures": repeated},
            "warnings": [{"id": "low_detail_record_ratio"}],
        },
    )
    assert title.startswith("【変更なし】")
    assert "解析失敗" not in plain and "解析失敗" not in rich


def test_explicit_detection_args_take_precedence_over_quality_report(tmp_path):
    quality_path = tmp_path / "atwiki_quality.json"
    quality_path.write_text(
        json.dumps({"index": {"age_coverage": 0.5, "fast_path": False}}),
        encoding="utf-8",
    )
    out = tmp_path / "mail.txt"
    build_update_mail_body.main(
        [
            "--report-date",
            "20261021",
            "--result",
            "成功（差分なし）",
            "--changed",
            "false",
            "--age-coverage",
            "1.0",
            "--atwiki-quality-path",
            str(quality_path),
            "--out",
            str(out),
        ]
    )
    text = out.read_text(encoding="utf-8")
    assert "読み取り率 100%" in text
    assert "高速選定 無効" in text
    assert "読み取り率低下" not in text


def test_merged_mail_links_msdata_instead_of_attaching(tmp_path):
    url = (
        "https://github.com/murakotaro4/MS_data/releases/download/"
        "raw-snapshot-20261024-run-1/msData.json"
    )
    out, html = tmp_path / "mail.txt", tmp_path / "mail.html"
    build_update_mail_body.main(
        [
            "--report-date",
            "20261024",
            "--result",
            "マージ済み",
            "--changed",
            "true",
            "--release-url",
            "https://example.test/release",
            "--msdata-url",
            url,
            "--out",
            str(out),
            "--html-out",
            str(html),
        ]
    )
    text = out.read_text(encoding="utf-8")
    assert f"msData.json（今回のデータ）: {url}" in text
    assert text.index("msData.json（今回のデータ）") < text.index(
        "取得元・差分レポート"
    )
    assert "msData.json download" not in text
    assert f'href="{url}"' in html.read_text(encoding="utf-8")
