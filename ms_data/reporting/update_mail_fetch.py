"""通知の取得情報から要確認カードと技術情報を組み立てる。"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from ms_data.reporting.update_mail_audit_cards import MailCard

MAIL_FIELDS = {
    "run_id": ("今回の実行ID", "", "今回のGitHub Actions実行を識別します。"),
    "source_run_id": (
        "データ更新元の実行ID",
        "",
        "取得・更新を行ったGitHub Actions実行を識別します。",
    ),
    "detail_fetch_failed": (
        "詳細ページの取得失敗",
        "ページ",
        "取得できなかったページ数/再取得候補数。前回の値を維持します。",
    ),
    "browser_rendering_pages": (
        "代替取得のページ数",
        "",
        "直接取得が拒否され、Cloudflare Browser Rendering で取り直したページ数です。",
    ),
    "browser_rendering_seconds": (
        "代替取得のブラウザ時間",
        "秒",
        "無料枠は1日10分です。",
    ),
    "browser_rendering_budget_skips": (
        "代替取得の上限による見送り",
        "ページ",
        "1回の実行あたりの上限に達して取得しなかったページ数です。",
    ),
    "atwiki_quality_warnings": (
        "atwiki取得品質の警告",
        "",
        "atwiki品質レポートが出した警告のIDです。",
    ),
    "レコード数": (
        "レコード数",
        "",
        "1レコードは機体の1LV分。+は追加、-は削除、~は変更のレコード数です。",
    ),
}
# detect-changed の --min-age-coverage 既定値。検出時の実際の値が届かない場合だけ使う。
MIN_AGE_COVERAGE = Decimal("0.95")
FALLBACK_REASONS = {
    "none": ("切替なし", "全件取得への切替はありません。"),
    "force_full": ("全件取得指定", "指定により全ページを再取得候補にしました。"),
    "missing_previous_provenance": (
        "前回実行情報なし",
        "前回の実行時刻が不明なため、全ページを再取得候補にしました。",
    ),
    "low_age_coverage": (
        "更新経過時間の読み取り不足",
        "一覧の更新経過時間を十分に読めず、全ページを再取得候補にしました。",
    ),
    "revalidate": (
        "週次再検証",
        "ページ更新時刻と前回取得時刻を比較して選定します。全件取得とは限りません。",
    ),
}


def _mail_field(key: str, value: str) -> str:
    """生の値を再計算せず、HTML・テキスト共通の説明を付ける。"""
    if key not in MAIL_FIELDS:
        return f"{key}: {value}"
    label, unit, description = MAIL_FIELDS[key]
    if label != key:
        label = f"{label}（{key}）"
    return f"{label}: {value}{unit} — {description}"


def format_mail_line(line: str) -> str:
    if line.startswith("- ") and ": " in line:
        key, value = line[2:].split(": ", 1)
        return f"- {_mail_field(key, value)}"
    return line


def _rate(value: str) -> tuple[str, Decimal | None]:
    """0〜1 の比率を百分率の表示と比較用の値にする。読めなければ値は None。"""
    try:
        rate = Decimal(value)
    except InvalidOperation:
        return value, None
    if rate.is_finite() and 0 <= rate <= 1:
        return f"{(rate * 100).normalize():f}%", rate
    return value, None


def _coverage(facts: dict[str, str]) -> tuple[str, Decimal | None]:
    """読み取り率の表示と、しきい値判定に使える値を返す。"""
    return _rate(facts.get("age_coverage", ""))


def _min_coverage(facts: dict[str, str]) -> tuple[str, Decimal]:
    """detect-changed が実際に使ったしきい値を返す。未指定・不正なら既定値。"""
    text, rate = _rate(facts.get("min_age_coverage", ""))
    if rate is None:
        return _rate(str(MIN_AGE_COVERAGE))[0], MIN_AGE_COVERAGE
    return text, rate


def _detail_failure_title(facts: dict[str, str]) -> str:
    failed = facts.get("detail_fetch_failed")
    if not failed:
        return "詳細ページの取得失敗率が高い"
    if errors := facts.get("detail_parse_errors"):
        return f"詳細ページの処理失敗: {failed}ページ（うち解析エラー{errors}ページ）"
    return f"詳細ページの取得失敗: {failed}ページ"


def build_technical_lines(facts: dict[str, str], *, has_detail_link: bool) -> list[str]:
    """平常時は取得の概要を1行にまとめ、選定方式の切替時だけ理由を添える。"""
    parts: list[str] = []
    if "candidate_count" in facts:
        parts.append(
            f"再取得候補 {facts['candidate_count']}ページ（URL重複排除後の選定数）"
        )
    if "age_coverage" in facts:
        parts.append(f"一覧の更新経過時間読み取り率 {_coverage(facts)[0]}")
    if "fast_path" in facts:
        value = {"true": "有効", "false": "無効"}.get(
            facts["fast_path"], facts["fast_path"]
        )
        parts.append(f"高速選定 {value}")
    items = ["取得の概要: " + "・".join(parts)] if parts else []
    if "fallback_reason" in facts:
        reason = facts["fallback_reason"]
        if reason != "none":
            label, meaning = FALLBACK_REASONS.get(
                reason, (reason, "再取得対象の選定理由です。")
            )
            items.append(f"選定方式: {label}（{reason}）。{meaning}")
    for key, value in facts.items():
        if key in {
            "実行日",
            "結果",
            "msData.json変更",
            "raw snapshot release",
            "msData.json download",
            "candidate_count",
            "fast_path",
            "age_coverage",
            "fallback_reason",
            "min_age_coverage",
            "repeated_parse_failures",
            "detail_parse_errors",
        }:
            continue
        # 実行IDは詳細レポートのリンク先で分かるため、リンクがある場合は省く。
        if has_detail_link and key in {"run_id", "source_run_id"}:
            continue
        if key == "detail_fetch_failed" and "detail_parse_errors" in facts:
            items.append(_detail_failure_title(facts))
        else:
            items.append(_mail_field(key, value))
    return items


def build_fetch_attention(facts: dict[str, str]) -> list[MailCard]:
    """件名に先頭の警告が使われるため、読み取り率・連続解析失敗・失敗率の順に返す。"""
    attention: list[MailCard] = []
    coverage, rate = _coverage(facts)
    threshold_text, threshold = _min_coverage(facts)
    if rate is not None and rate < threshold:
        attention.append(
            MailCard(
                f"一覧の更新経過時間の読み取り率低下: {coverage}",
                [
                    f"しきい値 {threshold_text} を下回りました。"
                    "一覧ページの形式変更などで更新を見落としている可能性があります。",
                    "次の対応: 詳細レポートで一覧の取得結果と選定方式を確認してください。",
                ],
            )
        )
    if names := facts.get("repeated_parse_failures"):
        attention.append(
            MailCard(
                f"解析失敗が継続: {names}",
                [
                    "ページは取得できましたが、2回以上続けて機体データを読み取れませんでした。",
                    "次の対応: atwikiの機体ページで必須項目の空欄や表の見出しを確認してください。",
                ],
            )
        )
    warning_ids = facts.get("atwiki_quality_warnings", "").split(", ")
    if "high_failure_rate" in warning_ids:
        skips = facts.get("browser_rendering_budget_skips", "")
        lines = [
            "処理に失敗したページは前回の値を維持し、次回以降の実行で取り直します。"
        ]
        if skips:
            lines.insert(
                0,
                f"うち{skips}ページは、代替取得（Cloudflare Browser Rendering）の"
                "1回の実行あたりの上限で見送りました。",
            )
        lines.append(
            "次の対応: 数日続く場合は、詳細レポートで失敗理由と代替取得の使用量を"
            "確認してください。"
        )
        attention.append(MailCard(_detail_failure_title(facts), lines))
    return attention
