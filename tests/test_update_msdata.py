from pathlib import Path

import pytest

from ms_data.pipeline import update_msdata

from helpers import read_json, write_json, write_override_file


def _override(name: str, values: dict[str, int], stale_values: dict[str, int]) -> dict:
    return {"MS名": name, "values": values, "stale_values": stale_values}


def _run_update(
    tmp_path: Path,
    *,
    base: object = None,
    incoming: object = None,
    overrides: list[dict] | None = None,
    raw_out: Path | None = None,
) -> tuple[int, Path]:
    msdata = tmp_path / "msData.json"
    if isinstance(base, bytes):
        msdata.write_bytes(base)
    elif isinstance(base, str):
        msdata.write_text(base, encoding="utf-8")
    elif base is not None:
        write_json(msdata, base)

    argv = ["--in-place", "--output", str(msdata)]
    if overrides is not None:
        overrides_dir = tmp_path / "official_overrides"
        write_override_file(overrides_dir, overrides)
        argv.extend(["--official-overrides-dir", str(overrides_dir)])
    else:
        argv.append("--no-official-overrides")
    if raw_out is not None:
        argv.extend(["--official-overrides-raw-out", str(raw_out)])
    if incoming is not None:
        incoming_path = tmp_path / "details.json"
        write_json(incoming_path, incoming)
        argv.append(str(incoming_path))
    return update_msdata.main(argv), msdata


def test_normalize_record_assigns_wiki_url(monkeypatch):
    monkeypatch.setattr(
        update_msdata,
        "INDEX_URL_MAP",
        {"ザクⅡ": "https://example.com/zaku2"},
        raising=False,
    )
    normalized = update_msdata.normalize_record({"MS名": "ザクII_LV1"})
    assert normalized["MS名"] == "ザクⅡ_LV1"
    assert normalized["wiki_url"] == "https://example.com/zaku2"


def test_stable_key_order_respects_priority():
    sample = {
        "MS名": "テスト_LV1",
        "耐ビーム補正": 10,
        "スピード": 100,
        "耐格闘補正": 5,
        "高速移動": 200,
        "耐実弾補正": 8,
        "射撃補正": 15,
        "格闘補正": 12,
        "スラスター": 60,
        "旋回_宇宙_通常時": 45,
        "旋回_地上_通常時": 40,
        "wiki_url": "https://example.com/test",
        "HP": 12000,
    }
    ordered = update_msdata.stable_key_order(sample)
    expected = [
        "MS名",
        "wiki_url",
        "HP",
        "耐実弾補正",
        "耐ビーム補正",
        "耐格闘補正",
        "射撃補正",
        "格闘補正",
        "スピード",
        "高速移動",
        "スラスター",
        "旋回_地上_通常時",
        "旋回_宇宙_通常時",
    ]
    assert [k for k in ordered if k in expected] == expected


@pytest.mark.parametrize(
    ("base", "incoming", "overrides", "expected"),
    [
        (
            [{"MS名": "ザクⅢ改_LV1", "HP": 27000, "スピード": 140}],
            [{"MS名": "ザクⅢ改_LV1", "HP": 23500, "スピード": 145}],
            [_override("ザクⅢ改_LV1", {"HP": 27000}, {"HP": 23500})],
            [{"MS名": "ザクⅢ改_LV1", "HP": 27000, "スピード": 145}],
        ),
        (
            [
                {
                    "MS名": "ザクⅢ改_LV3",
                    "HP": 28500,
                    "近スロット": 26,
                    "中スロット": 19,
                    "遠スロット": 11,
                }
            ],
            [
                {
                    "MS名": "ザクⅢ改_LV3",
                    "HP": 23000,
                    "近スロット": 27,
                    "中スロット": 22,
                    "遠スロット": 14,
                }
            ],
            [_override("ザクⅢ改_LV3", {"HP": 28500}, {"HP": 23000})],
            [
                {
                    "MS名": "ザクⅢ改_LV3",
                    "HP": 28500,
                    "近スロット": 27,
                    "中スロット": 22,
                    "遠スロット": 14,
                }
            ],
        ),
    ],
    ids=["partial_update_speed", "upper_level_hp_without_blocking_slots"],
)
def test_update_main_guards_official_values_during_partial_updates(
    tmp_path, capsys, base, incoming, overrides, expected
):
    rc, msdata = _run_update(
        tmp_path, base=base, incoming=incoming, overrides=overrides
    )
    assert rc == 0
    assert read_json(msdata) == expected
    assert "official-overrides" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("base", "incoming", "expected_raw", "expected_output"),
    [
        (
            [{"MS名": "ザクⅢ改_LV1", "HP": 27000}],
            [{"MS名": "ザクⅢ改_LV1", "HP": 23500}],
            [{"MS名": "ザクⅢ改_LV1", "HP": 23500}],
            [{"MS名": "ザクⅢ改_LV1", "HP": 27000}],
        ),
        (
            [
                {"MS名": "ザクⅢ改_LV1", "HP": 27000},
                {"MS名": "別機体_LV1", "HP": 12000},
            ],
            [{"MS名": "別機体_LV1", "HP": 12500}],
            [{"MS名": "別機体_LV1", "HP": 12500}],
            [
                {"MS名": "ザクⅢ改_LV1", "HP": 27000},
                {"MS名": "別機体_LV1", "HP": 12500},
            ],
        ),
    ],
    ids=["before_official_overrides", "excludes_unfetched_base_records"],
)
def test_update_main_writes_raw_snapshot(
    tmp_path, base, incoming, expected_raw, expected_output
):
    raw_out = tmp_path / "raw.json"
    overrides = [_override("ザクⅢ改_LV1", {"HP": 27000}, {"HP": 23500})]
    rc, msdata = _run_update(
        tmp_path, base=base, incoming=incoming, overrides=overrides, raw_out=raw_out
    )
    assert rc == 0
    assert read_json(raw_out) == expected_raw
    assert read_json(msdata) == expected_output


def test_load_official_overrides_normalizes_names_and_stale_values(tmp_path):
    overrides_dir = tmp_path / "official_overrides"
    write_override_file(
        overrides_dir,
        [_override("ザクIII改_LV1", {"HP": 27000}, {"HP": 23500})],
        filename="override.json",
    )
    assert update_msdata.load_official_overrides(overrides_dir) == {
        "ザクⅢ改_LV1": {"HP": {"value": 27000, "stale_value": 23500}}
    }


@pytest.mark.parametrize(
    "broken_base", ["{broken", b"\xff"], ids=["broken_json", "invalid_utf8"]
)
def test_update_main_warns_and_uses_default_for_unreadable_base(
    tmp_path, capsys, broken_base
):
    rc, msdata = _run_update(
        tmp_path,
        base=broken_base,
        incoming=[{"MS名": "テスト機_LV1", "HP": 10000}],
    )
    assert rc == 0
    assert read_json(msdata) == [{"MS名": "テスト機_LV1", "HP": 10000}]
    assert "warning: failed to load base data" in capsys.readouterr().err


def test_update_main_does_not_swallow_base_programming_error(tmp_path, monkeypatch):
    monkeypatch.setattr(
        update_msdata,
        "load_json",
        lambda path: (_ for _ in ()).throw(TypeError("bad base")),
    )
    with pytest.raises(TypeError, match="bad base"):
        _run_update(tmp_path, base="[]")


def test_load_index_url_map_normalizes_names_and_skips_invalid_entries(tmp_path):
    path = tmp_path / "index.json"
    write_json(
        path,
        [
            {"name": "ザクII", "url": "https://example.com/zaku2"},
            {"name": "名前のみ"},
            {"url": "https://example.com/url-only"},
            "dict ではない要素",
        ],
    )
    assert update_msdata.load_index_url_map(path) == {
        "ザクⅡ": "https://example.com/zaku2"
    }


def test_load_index_url_map_returns_empty_for_missing_broken_or_non_list(tmp_path):
    assert update_msdata.load_index_url_map(tmp_path / "missing.json") == {}
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert update_msdata.load_index_url_map(broken) == {}
    non_list = tmp_path / "non_list.json"
    non_list.write_text('{"name": "x"}', encoding="utf-8")
    assert update_msdata.load_index_url_map(non_list) == {}


def test_normalize_record_keeps_existing_wiki_url_and_ignores_non_str_name(
    monkeypatch,
):
    monkeypatch.setattr(
        update_msdata, "INDEX_URL_MAP", {"ザクⅡ": "https://example.com/new"}
    )
    kept = update_msdata.normalize_record(
        {"MS名": "ザクⅡ_LV1", "wiki_url": "https://example.com/old"}
    )
    assert kept["wiki_url"] == "https://example.com/old"

    unnamed = update_msdata.normalize_record({"MS名": 123})
    assert unnamed["MS名"] == 123
    assert "wiki_url" not in unnamed


def test_normalize_record_infers_deployment_from_turn_keys():
    both = update_msdata.normalize_record(
        {"旋回_地上_通常時": 40, "旋回_宇宙_通常時": 45}
    )
    assert (both["出撃_地上可"], both["出撃_宇宙可"]) == (True, True)
    ground = update_msdata.normalize_record({"旋回_地上_通常時": 40})
    assert (ground["出撃_地上可"], ground["出撃_宇宙可"]) == (True, False)
    space = update_msdata.normalize_record({"旋回_宇宙_通常時": 45})
    assert (space["出撃_地上可"], space["出撃_宇宙可"]) == (False, True)
    none = update_msdata.normalize_record({})
    assert "出撃_地上可" not in none and "出撃_宇宙可" not in none


def test_normalize_record_does_not_override_explicit_deployment():
    rec = update_msdata.normalize_record(
        {"出撃_宇宙可": True, "旋回_地上_通常時": 40, "旋回_宇宙_通常時": 45}
    )
    assert "出撃_地上可" not in rec
    assert rec["旋回_地上_通常時"] == 40


@pytest.mark.parametrize(
    ("record", "expected", "absent"),
    [
        (
            {
                "出撃_地上可": False,
                "出撃_宇宙可": True,
                "旋回_地上_通常時": 40,
                "旋回_地上_変形時": 30,
            },
            {"旋回_宇宙_通常時": 40, "旋回_宇宙_変形時": 30},
            ("旋回_地上_通常時", "旋回_地上_変形時"),
        ),
        (
            {
                "出撃_地上可": True,
                "出撃_宇宙可": False,
                "旋回_宇宙_通常時": 45,
                "旋回_宇宙_変形時": 35,
            },
            {"旋回_地上_通常時": 45, "旋回_地上_変形時": 35},
            ("旋回_宇宙_通常時", "旋回_宇宙_変形時"),
        ),
    ],
    ids=["space_only", "ground_only"],
)
def test_normalize_record_moves_turn_values_to_matching_side(record, expected, absent):
    normalized = update_msdata.normalize_record(record)
    for key, value in expected.items():
        assert normalized[key] == value
    for key in absent:
        assert key not in normalized


def test_normalize_record_turn_fix_keeps_existing_correct_side_values():
    rec = update_msdata.normalize_record(
        {
            "出撃_地上可": False,
            "出撃_宇宙可": True,
            "旋回_宇宙_通常時": 45,
            "旋回_地上_通常時": 40,
        }
    )
    assert rec["旋回_宇宙_通常時"] == 45
    assert rec["旋回_地上_通常時"] == 40


def test_normalize_record_drops_null_nullable_int_values():
    # set の反復順はハッシュ依存で "HP" と衝突し得るため、キーを固定する
    key = "スピード"
    assert key in update_msdata.NULLABLE_INT_KEYS
    rec = update_msdata.normalize_record({key: None, "HP": 100})
    assert key not in rec
    assert rec["HP"] == 100


def test_iter_records_from_files_handles_list_dict_and_rejects_scalar(tmp_path):
    as_list = tmp_path / "list.json"
    write_json(as_list, [{"MS名": "A_LV1"}, "skip"])
    as_dict = tmp_path / "dict.json"
    as_dict.write_text('{"MS名": "B_LV1"}', encoding="utf-8")
    names = [
        r["MS名"] for r in update_msdata.iter_records_from_files([as_list, as_dict])
    ]
    assert names == ["A_LV1", "B_LV1"]

    scalar = tmp_path / "scalar.json"
    scalar.write_text("123", encoding="utf-8")
    with pytest.raises(ValueError, match="Unsupported JSON structure"):
        list(update_msdata.iter_records_from_files([scalar]))


def test_merge_by_msname_last_wins_and_skips_unnamed():
    merged = update_msdata.merge_by_msname(
        [
            {"MS名": "A_LV1", "HP": 1},
            {"HP": 2},
            {"MS名": 5, "HP": 3},
            {"MS名": "A_LV1", "HP": 4},
        ]
    )
    assert merged == {"A_LV1": {"MS名": "A_LV1", "HP": 4}}
