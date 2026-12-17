from ms_data.scraping.detail_page import extract_source_rows
from ms_data.scraping.scrape_msdata import parse_details


def test_parse_details_space_only_fixture(load_fixture):
    per_level = parse_details(load_fixture("parse_details_space_only.html"))

    assert set(per_level) == {1}
    rec = per_level[1]
    assert rec["属性"] == "汎用"
    assert rec["出撃_地上可"] is False
    assert rec["出撃_宇宙可"] is True
    assert rec["環境適正_地上"] is False
    assert rec["環境適正_宇宙"] is True
    assert "旋回_地上_通常時" not in rec
    assert rec["旋回_宇宙_通常時"] == 72


def test_parse_details_transform_and_fullst_fixture(load_fixture):
    per_level = parse_details(load_fixture("parse_details_transform_fullst.html"))

    assert set(per_level) == {1, 2}
    lv1 = per_level[1]
    lv2 = per_level[2]

    assert lv1["属性"] == "強襲"
    assert lv1["スピード_変形時"] == 190
    assert lv1["高速移動_変形時"] == 235
    assert lv1["射撃補正_変形時"] == 38
    assert lv1["格闘補正_変形時"] == 30
    assert lv1["旋回_地上_変形時"] == 95
    assert [entry["name"] for entry in lv1["fullst"]] == ["強行出撃", "AD-PA", "AD-PA"]
    assert [entry["points"] for entry in lv1["fullst"]] == [None, 2200, 4400]

    assert [entry["name"] for entry in lv2["fullst"]] == ["強行出撃"]
    assert all(entry["points"] is None for entry in lv2["fullst"])


HALFWIDTH_LABELS_HTML = """
<title>ファントムガンダム</title>
<div id="table_hanyou"><table>
  <tr><th></th><th>LV1</th></tr>
  <tr><th>Cost</th><td>750</td></tr>
  <tr><th>機体HP</th><td>28000</td></tr>
  <tr><th>耐実弾補正</th><td>28</td></tr>
  <tr><th>耐ビーム補正</th><td>25</td></tr>
  <tr><th>耐格闘補正</th><td>29</td></tr>
  <tr><th>射撃補正</th><td>35</td></tr>
  <tr><th>格闘補正</th><td>40</td></tr>
  <tr><th>スピード&lt;通常時&gt;</th><td>140</td></tr>
  <tr><th>スピード&lt;変形時&gt;</th><td>195</td></tr>
  <tr><th>高速移動&lt;通常時&gt;</th><td>225</td></tr>
  <tr><th>高速移動&lt;変形時&gt;</th><td>240</td></tr>
  <tr><th>スラスター</th><td>80</td></tr>
  <tr><th>旋回（地上）&lt;通常時&gt;[度/秒]</th><td>81</td></tr>
  <tr><th>旋回（地上）&lt;変形時&gt;[度/秒]</th><td>66</td></tr>
  <tr><th>旋回（宇宙）&lt;通常時&gt;[度/秒]</th><td>87</td></tr>
  <tr><th>旋回（宇宙）&lt;変形時&gt;[度/秒]</th><td>72</td></tr>
</table></div>
<h3>パーツスロット</h3>
<table>
  <tr><th>近距離</th><td>22</td></tr>
  <tr><th>中距離</th><td>21</td></tr>
  <tr><th>遠距離</th><td>13</td></tr>
</table>
"""


def test_parse_details_halfwidth_mode_labels() -> None:
    records = parse_details(HALFWIDTH_LABELS_HTML)

    assert set(records) == {1}
    rec = records[1]
    assert rec["MS名"] == "ファントムガンダム_LV1"
    assert rec["スピード"] == 140
    assert rec["スピード_変形時"] == 195
    assert rec["高速移動"] == 225
    assert rec["高速移動_変形時"] == 240
    assert rec["旋回_地上_通常時"] == 81
    assert rec["旋回_地上_変形時"] == 66
    assert rec["旋回_宇宙_通常時"] == 87
    assert rec["旋回_宇宙_変形時"] == 72


def test_extract_source_rows_preserves_halfwidth_mode_labels() -> None:
    levels, rows = extract_source_rows(HALFWIDTH_LABELS_HTML)

    assert levels == [1]
    assert rows["スピード"] == ("スピード<通常時>", ["140"])
    assert rows["高速移動_変形時"] == ("高速移動<変形時>", ["240"])
    assert rows["旋回_宇宙_変形時"] == ("旋回（宇宙）<変形時>[度/秒]", ["72"])


def test_parse_details_tr5_sparse_fullst_keeps_lv4_record(load_fixture):
    per_level = parse_details(load_fixture("parse_details_tr5_sparse_fullst.html"))

    assert set(per_level) == {1, 2, 3, 4}
    assert per_level[3]["MS名"] == "ギャプランTR-5_LV3"
    assert per_level[4]["MS名"] == "ギャプランTR-5_LV4"
    assert per_level[4]["コスト"] == 650
    assert per_level[4]["HP"] == 25000
    assert per_level[4]["スラスター"] == 55

    lv3_fullst = per_level[3]["fullst"]
    assert [entry["name"] for entry in lv3_fullst] == [
        "AD-PA",
        "シールド構造強化",
        "プロペラントタンク",
        "複合拡張パーツスロット",
        "シールド構造強化",
        "AD-PA",
    ]
    assert [entry["points"] for entry in lv3_fullst] == [
        None,
        1260,
        1890,
        2520,
        5040,
        7560,
    ]

    lv4_fullst = per_level[4]["fullst"]
    assert [entry["name"] for entry in lv4_fullst] == [
        "シールド構造強化",
        "プロペラントタンク",
        "複合拡張パーツスロット",
        "シールド構造強化",
        "AD-PA",
        "AD-PA",
    ]
    assert [entry["points"] for entry in lv4_fullst] == [
        None,
        None,
        None,
        None,
        None,
        630,
    ]


def test_parse_details_minimal_golden():
    html = """
    <html><head><title>ゴールデンMS</title></head>
    <body>
      <div id="table_hanyou">
        <table>
          <thead>
            <tr><th></th><th>LV1</th></tr>
          </thead>
          <tbody>
            <tr><th>機体HP</th><td>12000</td></tr>
            <tr><th>スピード</th><td>130</td></tr>
            <tr><th>スラスター</th><td>65</td></tr>
            <tr><th>高速移動</th><td>200</td></tr>
            <tr><th>射撃補正</th><td>20</td></tr>
            <tr><th>格闘補正</th><td>15</td></tr>
            <tr><th>耐ビーム補正</th><td>10</td></tr>
            <tr><th>耐実弾補正</th><td>12</td></tr>
            <tr><th>耐格闘補正</th><td>8</td></tr>
            <tr><th>旋回（地上）[度/秒]</th><td>81（盾装備時：78.6）</td></tr>
          </tbody>
        </table>
      </div>
      <h3>パーツスロット</h3>
      <table>
        <tr><th>近距離</th><td>10</td></tr>
        <tr><th>中距離</th><td>8</td></tr>
        <tr><th>遠距離</th><td>6</td></tr>
      </table>

      <h2>強化リスト情報</h2>
      <table>
        <tr><th>スピード強化</th><th>Lv1</th><td>200</td><td>効果:+2</td></tr>
        <tr><th>スピード強化</th><th>Lv2</th><td>400</td><td>効果:+3</td></tr>
      </table>

      <div id="label_sortie_G_S"></div>
      <div id="label_env_G_S"></div>
    </body></html>
    """
    per_level = parse_details(html)
    # 1レベルのみ抽出される想定
    assert set(per_level.keys()) == {1}
    rec = per_level[1]
    # 必須キーが満たされていること
    required = {
        "HP",
        "スピード",
        "スラスター",
        "高速移動",
        "射撃補正",
        "格闘補正",
        "耐ビーム補正",
        "耐実弾補正",
        "耐格闘補正",
        "近スロット",
        "中スロット",
        "遠スロット",
        "旋回_地上_通常時",
    }
    assert required.issubset(rec.keys())
    assert rec["HP"] == 12000
    assert rec["旋回_地上_通常時"] == 81  # 先頭整数を採用
    assert rec["近スロット"] == 10 and rec["中スロット"] == 8 and rec["遠スロット"] == 6
    # 出撃/環境適正
    assert rec["出撃_地上可"] is True and rec["出撃_宇宙可"] is True
    assert rec["環境適正_地上"] is True and rec["環境適正_宇宙"] is True
    # 属性判定（hanyou → 汎用）
    assert rec["属性"] == "汎用"
    # fullst が構築されている（points 昇順で2件）
    assert isinstance(rec.get("fullst"), list)
    assert [e["points"] for e in rec["fullst"]] == [200, 400]
