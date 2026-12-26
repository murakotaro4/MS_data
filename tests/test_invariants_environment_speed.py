"""環境別の通常スピードは、行の並びや表記によらず地上・宇宙を区別する。"""

from html import escape

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from ms_data.audit.detect_msdata_rollbacks import detect_numeric_changes
from ms_data.core.paths import MSDATA_SCHEMA
from ms_data.pipeline.update_msdata import normalize_record, stable_key_order
from ms_data.scraping.detail_page import extract_source_rows, parse_details
from ms_data.validation.validate_msdata import validate_schema

from helpers import make_ms_record

SPACE_SPEED = "スピード_宇宙_通常時"
_SPEED = st.integers(0, 300)


def _page(speed_rows: str) -> str:
    return f"""
    <title>Gファイター</title>
    <div id="table_sien"><table>
      <tr><th>支援</th><th>LV1</th><th>LV2</th></tr>
      <tr><th>Cost</th><td>400</td><td></td></tr>
      <tr><th>機体HP</th><td>18000</td><td></td></tr>
      <tr><th>耐実弾補正</th><td>24</td></tr>
      <tr><th>耐ビーム補正</th><td>18</td></tr>
      <tr><th>耐格闘補正</th><td>0</td></tr>
      <tr><th>射撃補正</th><td>35</td></tr>
      <tr><th>格闘補正</th><td>5</td></tr>
      {speed_rows}
      <tr><th>高速移動＜通常時＞</th><td>180</td></tr>
      <tr><th>スラスター</th><td>60</td></tr>
      <tr><th>旋回（地上）＜通常時＞[度/秒]</th><td>36</td></tr>
      <tr><th>旋回（宇宙）＜通常時＞[度/秒]</th><td>65</td></tr>
    </table></div>
    <h3>パーツスロット</h3><table>
      <tr><th>近距離</th><td>1</td></tr>
      <tr><th>中距離</th><td>13</td></tr>
      <tr><th>遠距離</th><td>14</td></tr>
    </table>
    """


@given(
    order=st.permutations([0, 1, 2]),
    speeds=st.tuples(_SPEED, _SPEED, _SPEED),
    brackets=st.sampled_from(["（{}）", "({})"]),
    mode=st.sampled_from(["＜通常時＞", "<通常時>"]),
)
@example(order=[0, 1, 2], speeds=(60, 140, 170), brackets="（{}）", mode="＜通常時＞")
def test_speeds_and_source_rows_are_independent(
    order: list[int], speeds: tuple[int, int, int], brackets: str, mode: str
) -> None:
    labels = [
        "スピード" + brackets.format("地上") + mode,
        "スピード" + brackets.format("宇宙") + mode,
        "スピード＜変形時＞",
    ]
    html = _page(
        "".join(
            f'<tr><th>{escape(labels[i])}</th><td colspan="2">{speeds[i]}</td></tr>'
            for i in order
        )
    )
    records = parse_details(html)
    assert set(records) == {1}
    levels, rows = extract_source_rows(html)
    assert levels == [1, 2]
    for i, key in enumerate(("スピード", SPACE_SPEED, "スピード_変形時")):
        assert records[1][key] == speeds[i]
        assert rows[key] == (labels[i], [str(speeds[i])] * 2)


def test_space_speed_neither_replaces_nor_is_inferred_from_base_speed() -> None:
    space = "<tr><th>スピード（宇宙）＜通常時＞</th><td>140</td></tr>"
    assert parse_details(_page(space)) == {}
    ground = "<tr><th>スピード（地上）＜通常時＞</th><td>60</td></tr>"
    for rows in (
        ground,
        ground + space.replace("140", "-"),
        "<tr><th>スピード</th><td>60</td></tr>",
    ):
        record = parse_details(_page(rows))[1]
        assert record["スピード"] == 60
        assert SPACE_SPEED not in record


def test_space_speed_is_an_optional_numeric_field() -> None:
    base = make_ms_record("Gファイター_LV1", スピード=60, スピード_変形時=170)
    record = {**base, SPACE_SPEED: 140}
    assert not validate_schema([make_ms_record(), record], MSDATA_SCHEMA)
    missing_base = record.copy()
    del missing_base["スピード"]
    assert validate_schema([missing_base], MSDATA_SCHEMA)
    assert normalize_record({**base, SPACE_SPEED: None}) == base
    ordered = list(stable_key_order(record))
    assert (
        ordered.index("スピード")
        < ordered.index(SPACE_SPEED)
        < ordered.index("スピード_変形時")
    )


def test_space_speed_decrease_is_audited_separately() -> None:
    record = make_ms_record(スピード=60, スピード_宇宙_通常時=140)
    old = {record["MS名"]: record}
    new = {record["MS名"]: {**record, SPACE_SPEED: 130}}
    assert [c["field"] for c in detect_numeric_changes(old, new)] == [SPACE_SPEED]


@pytest.mark.parametrize("value", [-1, 1.5, "140", True, None])
def test_schema_rejects_invalid_space_speed(value: object) -> None:
    assert validate_schema([make_ms_record(スピード_宇宙_通常時=value)], MSDATA_SCHEMA)
