import pytest

from kazami.jma.parse import JmaFormatError, parse_map, parse_pair, parse_station_table
from kazami.jma.regions import region_for

from .conftest import load_fixture


def by_id(records):
    return {r.station_id: r for r in records}


def test_parse_pair_distinguishes_unobserved_missing_and_zero():
    assert parse_pair([0, 0]) == (0.0, 0)  # 正常な0
    assert parse_pair([None, 5]) == (None, 5)  # 欠測など（フラグ保持）
    assert parse_pair([0, None]) == (None, None)  # 品質フラグ無し＝未観測。0にしない
    assert parse_pair(None) == (None, None)
    assert parse_pair([3.2, 0]) == (3.2, 0)
    with pytest.raises(JmaFormatError):
        parse_pair(["3.2", 0])


def test_parse_map_real_fixture():
    result = parse_map(load_fixture("map_20261201150000.json"))
    records = by_id(result.records)
    assert result.warnings == []
    assert len(records) == 10

    chitose = records["14296"].values
    assert chitose["temp"] == (4.8, 0)
    assert chitose["snow_depth"] == (0.0, 0)  # 正常な積雪0cm

    shumarinai = records["15041"].values
    assert shumarinai["snow_depth"] == (34.0, 0)

    # 宗谷岬は積雪深を観測しない: 項目自体が無い。降雪量は [0, null] で届くが未観測扱い
    soyamisaki = records["11001"].values
    assert "snow_depth" not in soyamisaki
    assert soyamisaki["snowfall_1h"] == (None, None)

    # 東京の積雪深は値なし・フラグ5
    assert records["44132"].values["snow_depth"] == (None, 5)
    # 下関の気温は欠測（フラグ5）
    assert records["81428"].values["temp"] == (None, 5)
    # 風向は整数
    wind_dir = records["14296"].values["wind_dir"][0]
    assert isinstance(wind_dir, int)


def test_as_columns_fills_absent_items_with_null():
    record = by_id(parse_map(load_fixture("map_20261201150000.json")).records)["11001"]
    cols = record.as_columns()
    assert cols["snow_depth"] is None and cols["snow_depth_aq"] is None
    assert cols["temp"] == 4.0 and cols["temp_aq"] == 0


def test_parse_map_bad_value_becomes_warning_not_failure():
    result = parse_map({"14296": {"temp": ["x", 0], "humidity": [80, 0]}})
    values = result.records[0].values
    assert values["temp"] == (None, None)
    assert values["humidity"] == (80.0, 0)
    assert len(result.warnings) == 1


@pytest.mark.parametrize("payload", [{}, [], {"abc": {}}, {"14296": [1, 2]}])
def test_parse_map_rejects_bad_structure(payload):
    with pytest.raises(JmaFormatError):
        parse_map(payload)


def test_parse_station_table():
    stations = {s.station_id: s for s in parse_station_table(load_fixture("amedastable.json"))}
    chitose = stations["14296"]
    assert chitose.name_ja == "千歳"
    assert chitose.lat == pytest.approx(42 + 46.5 / 60)
    assert chitose.lon == pytest.approx(141 + 41.5 / 60)
    assert chitose.alt_m == 22
    assert chitose.has_temp == 1 and chitose.has_snow == 1
    assert (chitose.pref_name, chitose.area_name, chitose.region_name) == ("北海道", "石狩地方", "北海道")

    fuji = stations["50066"]  # elems 10001011: 気温・日照・湿度・気圧
    assert (fuji.has_temp, fuji.has_precip, fuji.has_wind, fuji.has_snow, fuji.has_pressure) == (1, 0, 0, 0, 1)

    assert stations["11001"].has_snow == 0  # 宗谷岬
    assert stations["63071"].pref_name == "兵庫県"


def test_regions_cover_all_known_prefixes():
    prefixes = [f"{n}" for n in range(11, 25)] + [
        "31", "32", "33", "34", "35", "36", "40", "41", "42", "43", "44", "45", "46", "48", "49",
        "50", "51", "52", "53", "54", "55", "56", "57", "60", "61", "62", "63", "64", "65",
        "66", "67", "68", "69", "71", "72", "73", "74", "81", "82", "83", "84", "85", "86", "87", "88",
        "91", "92", "93", "94",
    ]
    assert all(region_for(p) is not None for p in prefixes)
    assert region_for("81").region_name == "九州北部"  # 山口県
    assert region_for("99") is None
