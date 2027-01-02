"""通知本文の監査 Markdown を読み取り、サマリ・明細・取得証拠の整合を検証する。"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from ms_data.reporting.update_mail_markdown import _cells, _count, _facts, _plain

AUDIT_SUMMARY_HEADINGS = (
    "巻き戻りガード",
    "official_overrides監査",
    "取得元スロット監査",
)
SOURCE_EVIDENCE_HEADING = "登録補正 / 取得証拠"
SOURCE_HOLD_HEADING = "部分保留エラー・補正証拠"

OVERRIDE_STATUSES = {
    "protected_rollback",
    "source_changed",
    "upstream_current",
    "protected_by_override",
    "already_protected",
    "current_matches_override",
    "missing_current",
    "source_hold_unverified_previous",
}
SOURCE_OK = {"ok", "approved_correction"}
SOURCE_COUNT_ACTIONS = {
    "held_record_count": {
        "retained_previous",
        "retained_previous_with_approved_correction",
        "previous_unverified_retained",
        "skipped_new_record",
    },
    "approved_record_count": {"approved_override"},
    "fallback_corrected_record_count": {"retained_previous_with_approved_correction"},
    "previous_unverified_count": {"previous_unverified_retained"},
}
_DETAIL_COUNTS = {
    "巻き戻りガード": {
        "protected_rollback": ("ガード / ブロック対象", "種別"),
        "numeric_decrease": ("ガード / 数値低下の注意候補", "種別"),
        "mixed_level_change": ("ガード / LV間で増減が混在した候補", ""),
    },
    "official_overrides監査": {
        "protected_by_override": ("登録補正 / 適用中", "状態"),
        "upstream_current": ("登録補正 / 撤去候補", "状態"),
        "protected_rollback": ("登録補正 / 要確認", "状態"),
        "source_changed": ("登録補正 / 要確認", "状態"),
        "missing_current": ("登録補正 / 要確認", "状態"),
        "source_hold_unverified_previous": ("登録補正 / 要確認", "状態"),
        "review_due": ("登録補正 / 期限確認", "期限状態"),
        "remove_due": ("登録補正 / 期限確認", "期限状態"),
    },
}


@dataclass
class AuditIssue:
    """監査 Markdown の形式不備・整合不一致を表す警告項目。"""

    title: str
    lines: list[str] = field(default_factory=list)


@dataclass
class ParsedAudit:
    """読み取りと整合検証を終えた監査データ。"""

    summaries: dict[str, dict[str, str]]
    parsed: dict[str, list[dict[str, str]]]
    source_rows: list[dict[str, str]]
    issues: list[AuditIssue]


def _audit_tables(lines: list[str]) -> tuple[list[dict[str, str]], list[str]]:
    """監査の表を検証し、未知形式・壊れた行を捨てず別枠に残す。"""
    rows: list[dict[str, str]] = []
    remainder: list[str] = []
    headers: list[str] = []
    group = ""
    for index, line in enumerate(lines):
        if line.startswith("### "):
            group = _plain(line[4:])
            continue
        if not line.startswith("|"):
            if line.strip() and line != "該当なし":
                remainder.append(line)
            continue
        if re.fullmatch(r"[| :\-]+", line):
            continue
        values = _cells(line)
        if index + 1 < len(lines) and re.fullmatch(r"[| :\-]+", lines[index + 1]):
            headers = values
        elif (
            len(headers) != len(values)
            or len(set(headers)) != len(headers)
            or "MS名" not in headers
        ):
            remainder.append(line)
        elif (values[0] == "なし" and not any(values[1:])) or (
            values[headers.index("MS名")] == "なし"
            and not any(v for i, v in enumerate(values) if headers[i] != "MS名")
        ):
            continue
        else:
            row = dict(zip(headers, values, strict=True))
            if group:
                row["機体・項目の組"] = group
            rows.append(row)
    return rows, remainder


def _parse_detail_sections(
    sections: dict[str, list[str]],
) -> tuple[dict[str, list[dict[str, str]]], list[AuditIssue]]:
    """監査明細の表を読み、読み取れない行は原文のまま要確認へ回す。"""
    parsed: dict[str, list[dict[str, str]]] = {}
    issues: list[AuditIssue] = []
    for heading, lines in sections.items():
        if (
            heading.startswith(("ガード / ", "登録補正 / "))
            or heading == SOURCE_HOLD_HEADING
        ):
            parsed[heading], remainder = _audit_tables(lines)
            if remainder:
                issues.append(
                    AuditIssue(
                        f"監査明細の確認: {heading}",
                        ["監査の原文を確認してください。", *remainder],
                    )
                )
    return parsed, issues


def _read_summaries(
    sections: dict[str, list[str]],
) -> tuple[dict[str, dict[str, str]], list[AuditIssue]]:
    """監査サマリの箇条書きを読み、重複・読み取り不能を要確認へ回す。"""
    summaries = {
        heading: _facts(sections[heading])
        for heading in AUDIT_SUMMARY_HEADINGS
        if heading in sections
    }
    issues: list[AuditIssue] = []
    for heading, values in summaries.items():
        bullets = [line for line in sections[heading] if line.startswith("- ")]
        if len(bullets) != len(values):
            issues.append(
                AuditIssue(
                    f"{heading}: 監査サマリの形式を確認",
                    ["重複または読み取れない項目があります。", *bullets],
                )
            )
    return summaries, issues


def _source_summary_issue(
    summary: dict[str, str],
    rows: list[dict[str, str]],
    status_labels: Mapping[str, tuple[str, str]],
) -> AuditIssue | None:
    """機体＋LV単位の件数・状態・明細を照合し、欠損を正常と見なさない。"""
    counts = {key: _count(summary.get(key)) for key in SOURCE_COUNT_ACTIONS}
    status = summary.get("status")
    if status not in SOURCE_OK | {"partial_hold"} or any(
        count is None for count in counts.values()
    ):
        # 未知状態・欠損・不正な数値はサマリ項目の表示時に別途警告する。
        return None
    expected_status = (
        "partial_hold"
        if counts["held_record_count"]
        else "approved_correction" if counts["approved_record_count"] else "ok"
    )
    issues = []
    if status != expected_status:
        issues.append(f"状態: {status} / 件数から期待される状態: {expected_status}")
    actions_by_record: dict[str, set[str]] = {}
    for row in rows:
        name, action = row.get("MS名", ""), row.get("処置", "")
        if not name or action not in (
            SOURCE_COUNT_ACTIONS["held_record_count"] | {"approved_override"}
        ):
            issues.append("対象名または処置が読み取れない明細があります。")
            break
        actions_by_record.setdefault(name, set()).add(action)
    if any(len(actions) != 1 for actions in actions_by_record.values()):
        issues.append("同じ機体＋LVに複数の処置が記録されています。")
    for key, actions in SOURCE_COUNT_ACTIONS.items():
        actual = sum(
            bool(record_actions & actions)
            for record_actions in actions_by_record.values()
        )
        if counts[key] != actual:
            issues.append(
                f"{status_labels[key][0]}: サマリ {counts[key]} / 明細 {actual}"
            )
    if issues:
        return AuditIssue(
            "取得元スロット監査の整合性を確認",
            [
                "監査の状態・件数・対象明細が整合していません。監査レポートを確認してください。",
                *issues,
            ],
        )
    return None


def _reconcile_override_total(
    summaries: dict[str, dict[str, str]],
    source_rows: list[dict[str, str]],
) -> AuditIssue | None:
    """登録補正の対象総数・状態件数・取得証拠を突き合わせる。

    監査状態は疎なCounter。総数と一意な取得証拠が揃った時だけ、省略された状態を
    0件として `summaries` に補う。
    """
    override = summaries.get("official_overrides監査", {})
    status_counts = {
        key: _count(value)
        for key, value in override.items()
        if key not in {"対象値", "review_due", "remove_due", "期限到達値の取得証拠不足"}
    }
    unique_rows = {(row.get("MS名"), row.get("項目")) for row in source_rows}
    total = _count(override.get("対象値"))
    known_total = sum(value for value in status_counts.values() if value is not None)
    counts_readable = all(value is not None for value in status_counts.values())
    evidence_matches = (
        total is not None
        and counts_readable
        and known_total == total
        and len(unique_rows) == len(source_rows) == total
        and all(name and key for name, key in unique_rows)
    )
    if evidence_matches and all(key in OVERRIDE_STATUSES for key in status_counts):
        summaries["official_overrides監査"] = {
            **dict.fromkeys(OVERRIDE_STATUSES, "0"),
            **override,
        }
    elif "対象値" in override and not evidence_matches:
        return AuditIssue(
            "登録補正の監査情報を確認してください",
            [
                "対象値・状態件数・取得証拠が整合していません。監査レポートを確認してください。"
            ],
        )
    return None


def _override_target_issues(
    summary: dict[str, str],
    parsed: dict[str, list[dict[str, str]]],
    has_evidence: bool,
) -> list[AuditIssue]:
    """状態表は相互排他。通常未取得の2状態には専用明細がない。"""
    counts_by_target: dict[tuple[str, str], int] = {}
    for heading in ("登録補正 / 適用中", "登録補正 / 撤去候補", "登録補正 / 要確認"):
        for row in parsed.get(heading, []):
            target = (row.get("MS名", ""), row.get("項目", ""))
            counts_by_target[target] = counts_by_target.get(target, 0) + 1
    conflicts = sorted(
        f"{name or '対象不明'} / {field or '項目不明'}"
        for (name, field), count in counts_by_target.items()
        if count > 1
    )
    lines = []
    if conflicts:
        lines.extend(["状態別明細の対象が重複しています。", *conflicts])
    if has_evidence:
        evidence_targets = {
            (row.get("MS名", ""), row.get("項目", ""))
            for row in parsed.get("登録補正 / 取得証拠", [])
        }
        # already_protected/current_matches_overrideは専用状態表を出さない。
        unlisted = [
            _count(summary.get(status))
            for status in ("already_protected", "current_matches_override")
        ]
        targets = set(counts_by_target)
        if not targets <= evidence_targets or (
            all(count is not None for count in unlisted)
            and len(evidence_targets - targets)
            != sum(count for count in unlisted if count is not None)
        ):
            lines.append(
                "状態別明細の対象全体と取得証拠が整合していません。専用明細のない通常未取得対象を含め、欠落・状態の重複を確認してください。"
            )
    if lines:
        return [
            AuditIssue(
                "登録補正の状態別対象を確認",
                [*lines, "監査レポートで対象と状態を照合してください。"],
            )
        ]
    return []


def _detail_count_issues(
    summaries: dict[str, dict[str, str]],
    parsed: dict[str, list[dict[str, str]]],
    sections: dict[str, list[str]],
    status_labels: Mapping[str, tuple[str, str]],
) -> list[AuditIssue]:
    issues = []
    for summary_heading, specs in _DETAIL_COUNTS.items():
        summary = summaries.get(summary_heading, {})
        has_evidence = summary_heading == "official_overrides監査" and (
            "対象値" in summary or "登録補正 / 取得証拠" in sections
        )
        evidence_targets = {
            (row.get("MS名"), row.get("項目"))
            for row in parsed.get("登録補正 / 取得証拠", [])
        }
        # 旧通知のサマリだけの場合、明細未添付を維持欄で明示する。
        # 明細または対象総数のある監査では、各状態の対象をすべて照合する。
        if "対象値" not in summary and not any(
            heading in sections for heading, _ in specs.values()
        ):
            continue
        for status, (heading, column) in specs.items():
            count = _count(summary.get(status))
            if count is None:
                continue
            rows = [
                row
                for row in parsed.get(heading, [])
                if not column or row.get(column) == status
            ]
            targets = {(row.get("MS名"), row.get("項目")) for row in rows}
            valid = all(name and field for name, field in targets)
            actual = len(targets)
            if status == "mixed_level_change":
                groups = {row.get("機体・項目の組", "") for row in rows}
                valid = valid and all(groups)
                actual = len(groups)
            omitted = 0
            if status == "numeric_decrease":
                omitted = sum(
                    int(match[1])
                    for line in sections.get(heading, [])
                    if (match := re.fullmatch(r"- 省略: (\d+) 件", line))
                )
            if not valid or len(targets) != len(rows) or actual + omitted != count:
                label, unit = status_labels[status]
                issues.append(
                    AuditIssue(
                        f"{heading}: 明細を確認",
                        [
                            f"{label}: サマリ {count}{unit} / 一意な明細 {actual}{unit}。",
                            "状態別の件数・対象明細が整合していません。重複・不足・対象名を監査レポートで確認してください。",
                        ],
                    )
                )
            if has_evidence and not targets <= evidence_targets:
                issues.append(
                    AuditIssue(
                        f"{heading}: 取得証拠の対象を確認",
                        [
                            "対象明細と取得証拠の対象が一致しません。この通知では対象の今回取得値を確認できません。",
                            "監査レポートの機体・LV・項目と取得証拠を照合してください。",
                        ],
                    )
                )
        if summary_heading == "official_overrides監査":
            issues.extend(_override_target_issues(summary, parsed, has_evidence))
    return issues


def parse_audit_sections(
    sections: dict[str, list[str]],
    *,
    status_labels: Mapping[str, tuple[str, str]],
) -> ParsedAudit:
    """監査サマリと明細を読み取り、不整合を検証して返す。"""
    parsed, issues = _parse_detail_sections(sections)
    summaries, summary_issues = _read_summaries(sections)
    issues.extend(summary_issues)
    source_issue = _source_summary_issue(
        summaries.get("取得元スロット監査", {}),
        parsed.get(SOURCE_HOLD_HEADING, []),
        status_labels,
    )
    if source_issue:
        issues.append(source_issue)
    source_rows = parsed.get(SOURCE_EVIDENCE_HEADING, [])
    override_issue = _reconcile_override_total(summaries, source_rows)
    if override_issue:
        issues.append(override_issue)
    issues.extend(_detail_count_issues(summaries, parsed, sections, status_labels))
    return ParsedAudit(
        summaries=summaries,
        parsed=parsed,
        source_rows=source_rows,
        issues=issues,
    )
