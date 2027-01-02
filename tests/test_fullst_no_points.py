"""fullst の points 処理に関するテスト（数値/ハイフン/空セル/ソート）"""

import pytest

import ms_data.scraping.scrape_msdata as sm

_BASE_STATS: tuple[tuple[str, int, int], ...] = (
    ("機体HP", 10000, 1000),
    ("スピード", 120, 0),
    ("スラスター", 60, 2),
    ("高速移動", 180, 2),
    ("射撃補正", 15, 2),
    ("格闘補正", 10, 2),
    ("耐ビーム補正", 8, 1),
    ("耐実弾補正", 10, 1),
    ("耐格闘補正", 6, 1),
    ("旋回（地上）[度/秒]", 75, 1),
)
_BASE_SLOTS: tuple[tuple[str, int, int], ...] = (
    ("近距離", 8, 1),
    ("中距離", 6, 1),
    ("遠距離", 4, 1),
)


def _render_level_rows(specs: tuple[tuple[str, int, int], ...], lv_range: range) -> str:
    return "\n".join(
        f"<tr><th>{label}</th>"
        + "".join(f"<td>{base + step * (lv - 1)}</td>" for lv in lv_range)
        + "</tr>"
        for label, base, step in specs
    )


def _make_html_with_fullst(
    fullst_rows: str,
    *,
    levels: int = 1,
    header_row: str | None = None,
) -> str:
    """強化リスト情報テーブルを含む最小限のHTMLを生成する。"""
    lv_range = range(1, levels + 1)
    lv_headers = "".join(f"<th>LV{lv}</th>" for lv in lv_range)
    fullst_header = (
        header_row
        if header_row is not None
        else f"<tr><th>強化リスト名</th><th>リストLv</th>{lv_headers}<th>効果</th></tr>"
    )
    return f"""
    <html><head><title>テスト機体</title></head>
    <body>
      <div id="table_hanyou">
        <table>
          <thead><tr><th></th>{lv_headers}</tr></thead>
          <tbody>{_render_level_rows(_BASE_STATS, lv_range)}</tbody>
        </table>
      </div>
      <h3>パーツスロット</h3>
      <table>{_render_level_rows(_BASE_SLOTS, lv_range)}</table>

      <h2>強化リスト情報</h2>
      <table>
        {fullst_header}
        {fullst_rows}
      </table>

      <div id="label_sortie_G_S"></div>
      <div id="label_env_G_S"></div>
    </body></html>
    """


@pytest.mark.parametrize(
    ("row_html", "expected_entry"),
    [
        (
            "<tr><th>HP強化</th><th>Lv1</th><td>2580</td><td>効果:+500</td></tr>",
            {"name": "HP強化", "level": 1, "points": 2580},
        ),
        (
            "<tr><th>強行出撃</th><th>Lv1</th><td>-</td><td>効果:+500</td></tr>",
            {"name": "強行出撃", "level": 1, "points": None},
        ),
    ],
    ids=["numeric_points", "strong_sortie_hyphen"],
)
def test_fullst_single_entry(row_html, expected_entry):
    """数値セル、および強行出撃のハイフン（-）は fullst 項目として採用される。"""
    per_level = sm.parse_details(_make_html_with_fullst(row_html))

    assert 1 in per_level
    assert per_level[1]["fullst"] == [expected_entry]


@pytest.mark.parametrize(
    "row_html",
    [
        "<tr><th>HP強化</th><th>Lv1</th><td>-</td><td>効果:+500</td></tr>",
        "<tr><th>スピード強化</th><th>Lv1</th><td></td><td>効果:+2</td></tr>",
    ],
    ids=["non_special_hyphen", "empty_cell"],
)
def test_fullst_excludes_non_special_without_points(row_html):
    """強行出撃以外のハイフン（-）や空セルは fullst に含めない。"""
    per_level = sm.parse_details(_make_html_with_fullst(row_html))

    assert 1 in per_level
    assert "fullst" not in per_level[1]


def test_fullst_sort_none_first():
    """None（強行出撃のみ）を先頭に、その後 points 昇順でソートする。"""
    html = _make_html_with_fullst(
        """
        <tr><th>HP強化</th><th>Lv1</th><td>3000</td><td>効果:+500</td></tr>
        <tr><th>強行出撃</th><th>Lv1</th><td>-</td><td>効果:+2</td></tr>
        <tr><th>スラスター強化</th><th>Lv1</th><td>1000</td><td>効果:+5</td></tr>
        """
    )
    per_level = sm.parse_details(html)

    assert 1 in per_level
    fullst = per_level[1]["fullst"]
    assert [e["points"] for e in fullst] == [None, 1000, 3000]
    assert [e["name"] for e in fullst] == ["強行出撃", "スラスター強化", "HP強化"]


def test_fullst_fallback_with_none_points():
    """明示的な '-' は前Lv補完せず、当該Lvの fullst から除外する。"""
    html = _make_html_with_fullst(
        """
        <tr><th>HP強化</th><th>Lv1</th><td>2000</td><td>-</td><td>効果:+500</td></tr>
        <tr><th>HP強化</th><th>Lv2</th><td>4000</td><td>-</td><td>効果:+1000</td></tr>
        """,
        levels=2,
    )
    per_level = sm.parse_details(html)

    assert 1 in per_level and 2 in per_level
    assert [e["points"] for e in per_level[1]["fullst"]] == [2000, 4000]
    assert "fullst" not in per_level[2]


def test_fullst_skip_missing_points_per_level():
    """同じリストでも該当LVのpointsが無い場合は採用しない（強行出撃を除く）。"""
    html = _make_html_with_fullst(
        """
        <tr><th>HP強化</th><th>Lv1</th><td>2000</td><td>-</td><td>効果:+500</td></tr>
        <tr><th>AD-FCS</th><th>Lv1</th><td>1000</td><td>1100</td><td>効果:+5</td></tr>
        """,
        levels=2,
    )
    per_level = sm.parse_details(html)

    assert 2 in per_level
    assert per_level[2]["fullst"] == [{"name": "AD-FCS", "level": 1, "points": 1100}]


def test_fullst_fallback_when_upper_level_cells_are_blank():
    """上位Lvの強化値セルが空欄の場合、直前Lvの構成を points: None で補完する。"""
    html = _make_html_with_fullst(
        """
        <tr><th>シールド構造強化</th><th>Lv1</th><td>450</td><td></td><td>効果:+100</td></tr>
        <tr><th>複合拡張パーツスロット</th><th>Lv1</th><td>910</td><td></td><td>効果:+1</td></tr>
        """,
        levels=2,
    )
    per_level = sm.parse_details(html)

    assert per_level[1]["fullst"] == [
        {"name": "シールド構造強化", "level": 1, "points": 450},
        {"name": "複合拡張パーツスロット", "level": 1, "points": 910},
    ]
    assert per_level[2]["fullst"] == [
        {"name": "シールド構造強化", "level": 1, "points": None},
        {"name": "複合拡張パーツスロット", "level": 1, "points": None},
    ]


def test_fullst_strong_sortie_stays_first_when_mixed_with_fallback():
    """強行出撃と前Lv補完が混在する場合も、強行出撃を先頭に保つ。"""
    html = _make_html_with_fullst(
        """
        <tr><th>強行出撃</th><th>Lv1</th><td>-</td><td>-</td><td>効果:+500</td></tr>
        <tr><th>AD-PA</th><th>Lv1</th><td>450</td><td></td><td>効果:+1</td></tr>
        <tr><th>冷却補助システム</th><th>Lv1</th><td>910</td><td></td><td>効果:+2</td></tr>
        """,
        levels=2,
    )
    per_level = sm.parse_details(html)

    lv2_fullst = per_level[2]["fullst"]
    assert [e["name"] for e in lv2_fullst] == ["強行出撃", "AD-PA", "冷却補助システム"]
    assert all(e["points"] is None for e in lv2_fullst)


def test_fullst_same_section_upgrade_does_not_copy_previous_level():
    """同じ通常枠で上位リストLvが明記された場合、旧Lvを null 補完しない。"""
    html = _make_html_with_fullst(
        """
        <tr><th>AD-FCS</th><th>Lv1</th><td>100</td><td></td><td>射撃補正が1増加</td></tr>
        <tr><th>Lv2</th><td></td><td>200</td><td>射撃補正が2増加</td></tr>
        """,
        levels=2,
        header_row="<tr><th>リスト名</th><th>Lv</th><th>Lv1</th><th>Lv2</th><th>効果</th></tr>",
    )
    per_level = sm.parse_details(html)

    assert per_level[1]["fullst"] == [{"name": "AD-FCS", "level": 1, "points": 100}]
    assert per_level[2]["fullst"] == [{"name": "AD-FCS", "level": 2, "points": 200}]


def test_fullst_fallback_when_level_cells_are_missing():
    """当該LV列セルが欠落している場合は直前LVの構成で補完する。"""
    # LV2 列の <td> が丸ごと欠落している表（LV1 と効果の 2 セルのみ）
    html = _make_html_with_fullst(
        """
        <tr><th>強行出撃</th><th>Lv1</th><td>-</td><td>効果:+500</td></tr>
        <tr><th>AD-PA</th><th>Lv1</th><td>2780</td><td>効果:+3</td></tr>
        <tr><th>冷却補助システム</th><th>Lv1</th><td>3640</td><td>効果:+5</td></tr>
        """,
        levels=2,
    )
    per_level = sm.parse_details(html)

    assert 1 in per_level and 2 in per_level
    lv1_fullst = per_level[1]["fullst"]
    lv2_fullst = per_level[2]["fullst"]
    assert [e["name"] for e in lv1_fullst] == ["強行出撃", "AD-PA", "冷却補助システム"]
    assert [e["name"] for e in lv2_fullst] == [e["name"] for e in lv1_fullst]
    assert all(e["points"] is None for e in lv2_fullst)


def test_fullst_when_current_level_is_only_strong_sortie():
    """当該LVが強行出撃のみの場合、非特殊行を前Lvから補完しない。"""
    html = _make_html_with_fullst(
        """
        <tr><th>強行出撃</th><th>Lv1</th><td>-</td><td>-</td><td>効果:+500</td></tr>
        <tr><th>AD-PA</th><th>Lv1</th><td>2780</td><td>-</td><td>効果:+3</td></tr>
        <tr><th>冷却補助システム</th><th>Lv1</th><td>3640</td><td>-</td><td>効果:+5</td></tr>
        """,
        levels=2,
    )
    per_level = sm.parse_details(html)

    assert 1 in per_level and 2 in per_level
    assert [e["name"] for e in per_level[1]["fullst"]] == [
        "強行出撃",
        "AD-PA",
        "冷却補助システム",
    ]
    assert per_level[2]["fullst"] == [{"name": "強行出撃", "level": 1, "points": None}]


def test_fullst_only_strong_sortie_remains_single_entry():
    """強行出撃のみが正しいケースはそのまま維持する。"""
    html = _make_html_with_fullst(
        "<tr><th>強行出撃</th><th>Lv1</th><td>-</td><td>-</td><td>効果:+500</td></tr>",
        levels=2,
    )
    per_level = sm.parse_details(html)

    assert 1 in per_level and 2 in per_level
    for lv in (1, 2):
        assert per_level[lv]["fullst"] == [
            {"name": "強行出撃", "level": 1, "points": None}
        ]


def test_fullst_row_helpers_split_headers_and_cells():
    from bs4 import BeautifulSoup

    from ms_data.scraping import fullst

    assert fullst._row_list_name(["強化リスト", "Lv1", "スラスター強化"]) == (
        "スラスター強化"
    )
    assert fullst._row_list_name(["", "LV2", "MSレベル毎必要強化値"]) is None
    assert fullst._row_fullst_lv(["スラスター強化", "Lv3"]) == 3
    assert fullst._row_fullst_lv(["スラスター強化", "LV"]) is None

    soup = BeautifulSoup(
        "<h3>強化リスト情報</h3><table><tr><td>10</td><td>-</td><td>効果</td></tr></table>",
        "lxml",
    )
    table = fullst.find_fullst_table(soup)
    assert table is not None
    tds = table.find_all("td")
    points, present, blocked = fullst._parse_points_cells(
        tds, [1, 2, 3], list_name="スラスター強化"
    )
    assert points == {1: 10}
    assert present == {1, 2}
    assert blocked == {2}

    # 強行出撃は "-" を対象外扱いにしない
    _, _, blocked_forced = fullst._parse_points_cells(tds, [1, 2], list_name="強行出撃")
    assert blocked_forced == set()

    assert fullst.find_fullst_table(BeautifulSoup("<h3>別見出し</h3>", "lxml")) is None
