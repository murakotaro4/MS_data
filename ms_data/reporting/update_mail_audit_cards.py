"""検証済みの監査データから、通知メールの要確認・維持・取得証拠カードと文言を生成する。"""

from __future__ import annotations

from dataclasses import dataclass, field

from ms_data.reporting.update_mail_audit_parse import (
    SOURCE_COUNT_ACTIONS,
    SOURCE_EVIDENCE_HEADING,
    SOURCE_HOLD_HEADING,
    SOURCE_OK,
    parse_audit_sections,
)
from ms_data.reporting.update_mail_markdown import _count


@dataclass
class MailCard:
    title: str
    lines: list[str] = field(default_factory=list)
    values: list[tuple[str, str]] = field(default_factory=list)
    compact: bool = False
    target: tuple[str, str] | None = None


@dataclass
class AuditCards:
    """監査から作ったカード。追加順が通知の表示順になる。"""

    attention: list[MailCard] = field(default_factory=list)
    maintenance: list[MailCard] = field(default_factory=list)
    evidence: list[MailCard] = field(default_factory=list)
    has_summary: bool = False


STATUS_ACTIONS = {
    "protected_rollback": "更新停止対象です。監査の変更前・取得値と登録補正を照合してください。",
    "numeric_decrease": "監視対象の整数項目（機体＋LV＋項目）の確認候補です。数値低下だけでは誤りと確定できません。取得元と変更前後を確認してください。",
    "mixed_level_change": "機体＋項目の組数です。他の項目数と合計せず、LV別の増減を確認してください。",
    "source_changed": "採用値または取得値が登録補正の想定と異なります。取得証拠を照合して登録補正を見直してください。",
    "upstream_current": "登録補正の撤去対象です。取得証拠と独立した次回確認結果を確認して撤去してください。",
    "review_due": "再確認期限に到達しました（撤去判断期限の対象を除く）。取得元を再確認してください。確認完了数ではありません。",
    "remove_due": "撤去判断期限に到達しました。取得証拠と次回確認結果を照合して存続・撤去を判断してください。撤去完了数ではありません。",
    "missing_current": "採用値が監査で見つかりません。公開データと登録補正を確認してください。",
    "source_hold_unverified_previous": "未確認の公開済み値を保持しています。取得元と監査証拠を確認してください。",
    "held_record_count": "機体＋LV全体の更新候補を保留しました。取得元と監査の原値・比較値を確認してください。他の正常候補は通常レビューを継続します。",
    "previous_unverified_count": "正常な前値がなく、未確認の公開済み値を保持しています。監査証拠を確認してください。",
    "期限到達値の取得証拠不足": "今回の取得証拠が不足しています。再取得・解析結果を確認してから撤去を判断してください。",
}
STATUS_LABELS = {
    "protected_rollback": ("更新停止対象の巻き戻り", "項目"),
    "numeric_decrease": ("数値低下の確認候補", "項目"),
    "mixed_level_change": ("LV間で増減が混在する候補", "組"),
    "protected_by_override": ("補正値を維持した項目", "項目"),
    "upstream_current": ("取得元が補正値と一致した項目", "項目"),
    "source_changed": ("補正の想定と異なる項目", "項目"),
    "review_due": ("登録補正の再確認期限到達", "項目"),
    "remove_due": ("登録補正の撤去判断期限到達", "項目"),
    "missing_current": ("採用値が見つからない項目", "項目"),
    "source_hold_unverified_previous": ("未確認の公開済み値を保持した項目", "項目"),
    "held_record_count": ("LV単位の部分保留", "レコード"),
    "previous_unverified_count": ("未確認の前値を保持した数", "レコード"),
    "approved_record_count": ("承認済み補正を採用した数", "レコード"),
    "fallback_corrected_record_count": (
        "前値を承認済み補正で修復して保持した数",
        "レコード",
    ),
    "already_protected": ("今回の取得証拠なし・既存の補正値を維持", "項目"),
    "current_matches_override": ("今回の取得証拠なし・採用値が登録補正と一致", "項目"),
    "期限到達値の取得証拠不足": ("期限対象の取得証拠不足", "項目"),
}
_EVIDENCE_STATES = {
    "not_fetched": "今回未取得",
    "fetch_failed": "取得失敗",
    "parse_failed": "解析失敗",
    "value_missing": "解析後の値欠損",
    "cached_only": "キャッシュのみ",
    "not_parsed": "未解析",
    "match": "今回取得・補正値と一致",
    "mismatch": "今回取得・補正値と不一致",
}
_SOURCE_ACTIONS = {
    "retained_previous": "更新候補を保留し、前値を保持",
    "retained_previous_with_approved_correction": "更新候補を保留し、承認済み補正で前値を修復して保持",
    "previous_unverified_retained": "正常な前値なし・未確認の公開済み値を保持（要対応）",
    "skipped_new_record": "新規レコードの追加を保留",
    "approved_override": "承認済み補正を採用",
    "global_safety_stop_not_quarantined": "既存の全体安全停止（部分保留処理なし）",
}
_DETAIL_FOR_STATUS = {
    "protected_rollback": ("ガード / ブロック対象", "登録補正 / 要確認"),
    "numeric_decrease": ("ガード / 数値低下の注意候補",),
    "mixed_level_change": ("ガード / LV間で増減が混在した候補",),
    "source_changed": ("登録補正 / 要確認",),
    "upstream_current": ("登録補正 / 撤去候補",),
    "review_due": ("登録補正 / 期限確認",),
    "remove_due": ("登録補正 / 期限確認",),
    "missing_current": ("登録補正 / 要確認",),
    "source_hold_unverified_previous": ("登録補正 / 要確認",),
    "held_record_count": ("部分保留エラー・補正証拠",),
    "previous_unverified_count": ("部分保留エラー・補正証拠",),
    "期限到達値の取得証拠不足": ("登録補正 / 期限確認",),
}
_ROW_LOCATION_KEYS = {"URL", "WikiURL", "試行時刻", "取得時刻", "HTTP"}
_ROW_EVIDENCE_KEYS = {
    "種別",
    "状態",
    "期限状態",
    "前値の承認修復",
    "前値状態",
    "stale",
    "機体・項目の組",
}
_ROW_VALUE_LABELS = {
    "override": "登録補正値",
    "stale": "既知の旧値",
    "現在値": "採用値",
    "review_after": "再確認期限",
    "remove_after": "撤去判断期限",
    "変更後": "更新候補値",
}
_REQUIRED_SUMMARY_KEYS = {
    "巻き戻りガード": ("protected_rollback", "numeric_decrease", "mixed_level_change"),
    "official_overrides監査": ("review_due", "remove_due"),
    "取得元スロット監査": ("status", *SOURCE_COUNT_ACTIONS),
}


def _summary_item_card(
    key: str, value: str, parsed: dict[str, list[dict[str, str]]], cards: AuditCards
) -> None:
    """サマリ1項目を、対応が要るものは要確認へ、維持の報告は維持欄へ振り分ける。"""
    count = _count(value)
    if count == 0 and key in STATUS_LABELS:
        return
    label, unit = STATUS_LABELS.get(key, (key, ""))
    card = MailCard(f"{label}: {value}{unit}")
    if count is None or key not in STATUS_LABELS:
        if count is None:
            card.title = f"{label}: 未確認"
            card.lines.append(f"監査原文: {key}: {value}")
        card.lines.append("監査の値・状態を確認してください。")
        cards.attention.append(card)
    elif key in STATUS_ACTIONS:
        if any(parsed.get(section) for section in _DETAIL_FOR_STATUS.get(key, ())):
            card.compact = True
        else:
            card.lines.extend(
                [
                    STATUS_ACTIONS[key],
                    "対象の機体・LV・項目は、この通知の監査明細にありません。",
                ]
            )
        cards.attention.append(card)
    else:
        if key == "protected_by_override":
            card.lines.append(
                "取得元が既知の旧値だったため、登録済みの補正値を維持しました。新たな更新停止の件数ではありません。"
            )
            if not parsed.get("登録補正 / 適用中"):
                card.lines.append(
                    "対象の機体・LV・項目・値は、この通知の監査明細にありません。"
                )
        cards.maintenance.append(card)


def _summary_cards(
    summaries: dict[str, dict[str, str]],
    parsed: dict[str, list[dict[str, str]]],
    cards: AuditCards,
) -> None:
    """監査サマリの各項目をカードにし、必須項目の欠落も要確認へ回す。"""
    for heading, values in summaries.items():
        for key, value in values.items():
            if key == "監査情報":
                cards.attention.append(
                    MailCard(
                        f"{heading}: 監査情報が不足",
                        [
                            value,
                            "指定された監査レポートを確認してください。未取得は0件として扱いません。",
                        ],
                    )
                )
            elif key == "status":
                if value not in SOURCE_OK | {"partial_hold"}:
                    cards.attention.append(
                        MailCard(
                            "取得元スロット監査の状態を確認",
                            [f"状態: {value}", "監査レポートを確認してください。"],
                        )
                    )
            elif key != "対象値":
                _summary_item_card(key, value, parsed, cards)
        missing = [key for key in _REQUIRED_SUMMARY_KEYS[heading] if key not in values]
        if missing and "監査情報" not in values:
            cards.attention.append(
                MailCard(
                    f"{heading}: 件数を確認できません",
                    [
                        "不足している監査項目: " + "、".join(missing),
                        "監査レポートを確認してください。",
                    ],
                )
            )


def _row_status(heading: str, row: dict[str, str]) -> str | None:
    """明細1行が属する監査状態（`STATUS_ACTIONS` のキー）を決める。"""
    if heading == "ガード / LV間で増減が混在した候補":
        return "mixed_level_change"
    if heading == SOURCE_HOLD_HEADING:
        action = row.get("処置", "")
        if action == "approved_override":
            return "approved_record_count"
        if action in SOURCE_COUNT_ACTIONS["held_record_count"]:
            return "held_record_count"
        return action
    return row.get("期限状態") or row.get("状態") or row.get("種別")


def _row_values(
    row: dict[str, str], state: str
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """明細1行を、カード本体に出す値と取得証拠欄へ回す値に分ける。"""
    values: list[tuple[str, str]] = []
    extra_evidence: list[tuple[str, str]] = []
    for key, value in row.items():
        if key in {"MS名", "項目"} | _ROW_LOCATION_KEYS:
            continue
        if key in _ROW_EVIDENCE_KEYS:
            extra_evidence.append((key, value or "監査記録なし"))
            continue
        label = _ROW_VALUE_LABELS.get(key, key)
        if key == "取得値" and state not in {"match", "mismatch"}:
            label = "監査記録の値（今回の取得値として未確認）"
        if key == "処置":
            extra_evidence.append(("処置コード", value))
            value = _SOURCE_ACTIONS.get(value, value)
        values.append((label, value if value else "監査記録なし"))
    return values, extra_evidence


def _row_cards(
    parsed: dict[str, list[dict[str, str]]],
    source_rows: list[dict[str, str]],
    cards: AuditCards,
) -> None:
    """監査明細の各行を、対象（機体・LV＋項目）ごとのカードにする。"""
    lookup = {(row.get("MS名"), row.get("項目")): row for row in source_rows}
    for heading, rows in parsed.items():
        if heading == SOURCE_EVIDENCE_HEADING:
            continue
        for row in rows:
            name = row.get("MS名", "対象不明")
            target = (name, row.get("項目", "項目不明"))
            card = MailCard(f"{target[0]} / {target[1]}", target=target)
            info = lookup.get((name, row.get("項目")), {})
            state = info.get("取得状態", "")
            card.values, extra_evidence = _row_values(row, state)
            if state:
                card.lines.append("取得証拠: " + _EVIDENCE_STATES.get(state, state))
            elif heading.startswith("登録補正 / "):
                card.lines.append("取得証拠: この通知に対象の取得証拠なし")
            status = _row_status(heading, row)
            if status in STATUS_ACTIONS:
                card.lines.append("次の対応: " + STATUS_ACTIONS[status])
                cards.attention.append(card)
            elif heading == "登録補正 / 適用中" and state not in {"match", "mismatch"}:
                card.lines.append(
                    "次の対応: 取得証拠と補正維持の監査状態が整合しているか確認してください。"
                )
                cards.attention.append(card)
            elif status == "approved_record_count":
                card.lines.append("本人確認済みの有効な補正を採用しました。")
                cards.maintenance.append(card)
            elif heading == "登録補正 / 適用中" and status == "protected_by_override":
                card.lines.append(
                    "取得元の既知の旧値に対し、登録補正値を維持しました。"
                )
                cards.maintenance.append(card)
            else:
                card.lines.append(
                    "次の対応: 監査レポートで対象と状態を確認してください。"
                )
                cards.attention.append(card)
            details = [
                (key, value)
                for key, value in {**info, **row}.items()
                if key in _ROW_LOCATION_KEYS and value
            ]
            details.extend(extra_evidence)
            if details:
                cards.evidence.append(
                    MailCard(card.title, values=details, target=target)
                )


def _source_evidence_cards(
    source_rows: list[dict[str, str]], cards: AuditCards
) -> None:
    """明細に現れない取得証拠を根拠欄へ足し、取得・解析の失敗を要確認へ回す。"""
    for row in source_rows:
        target = (row.get("MS名", "対象不明"), row.get("項目", "項目不明"))
        title = f"{target[0]} / {target[1]}"
        state = row.get("取得状態", "")
        details = [
            (key, value)
            for key, value in row.items()
            if key not in {"MS名", "項目"} and value
        ]
        if details and not any(card.title == title for card in cards.evidence):
            cards.evidence.append(MailCard(title, values=details, target=target))
        if (
            state in {"fetch_failed", "parse_failed", "value_missing", "not_parsed"}
            or state not in _EVIDENCE_STATES
        ):
            cards.attention.append(
                MailCard(
                    title,
                    [
                        "取得証拠: " + _EVIDENCE_STATES.get(state, state),
                        "次の対応: 再取得・解析結果を確認してください。",
                    ],
                    target=target,
                )
            )


def build_audit_cards(sections: dict[str, list[str]]) -> AuditCards:
    """通知の節から監査を読み、照合結果と対象別カードを表示順に組み立てる。"""
    parsed_audit = parse_audit_sections(sections, status_labels=STATUS_LABELS)
    cards = AuditCards(
        attention=[MailCard(issue.title, issue.lines) for issue in parsed_audit.issues],
        has_summary=bool(parsed_audit.summaries),
    )
    _summary_cards(parsed_audit.summaries, parsed_audit.parsed, cards)
    _row_cards(parsed_audit.parsed, parsed_audit.source_rows, cards)
    _source_evidence_cards(parsed_audit.source_rows, cards)
    return cards
