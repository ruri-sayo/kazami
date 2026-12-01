"""画面で扱う指標の定義（API と画面で共有する）。

domain は地図の色尺度の固定範囲。アニメーション中も変えない（時刻間で色を比較できるように）。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class ElementDef:
    key: str
    label: str
    unit: str
    column: str  # observations の列
    domain: tuple[float, float]
    palette: str  # temp / snow / precip / wind / humidity / sun / pressure / diverging
    decimals: int = 1
    scale: float = 1.0  # 表示単位への換算（日照: 時間→分）
    diff_hours: int | None = None  # 差分指標なら比較する時間差
    note: str = ""

    def as_dict(self) -> dict:
        d = asdict(self)
        d["domain"] = list(self.domain)
        return d


ELEMENTS: dict[str, ElementDef] = {
    e.key: e
    for e in [
        ElementDef("temp", "気温", "℃", "temp", (-20, 35), "temp"),
        ElementDef("snow_depth", "積雪深", "cm", "snow_depth", (0, 200), "snow", decimals=0),
        ElementDef("precip_1h", "1時間降水量", "mm", "precip_1h", (0, 50), "precip"),
        ElementDef("precip_24h", "24時間降水量", "mm", "precip_24h", (0, 200), "precip",
                   note="気象庁が算出した前24時間の降水量"),
        ElementDef("temp_diff_1h", "1時間気温変化", "℃", "temp", (-5, 5), "diverging", diff_hours=1),
        ElementDef("temp_diff_24h", "24時間気温変化", "℃", "temp", (-10, 10), "diverging", diff_hours=24),
        ElementDef("snow_diff_24h", "24時間積雪深変化", "cm", "snow_depth", (-30, 30), "diverging", decimals=0,
                   diff_hours=24, note="積雪深の差。降雪量ではない"),
        ElementDef("wind_speed", "風速（10分平均）", "m/s", "wind_speed", (0, 20), "wind"),
        ElementDef("humidity", "湿度", "%", "humidity", (20, 100), "humidity", decimals=0),
        ElementDef("sun_1h", "日照時間（前1時間）", "分", "sun_1h", (0, 60), "sun", decimals=0, scale=60.0),
        ElementDef("sea_level_pressure", "海面気圧", "hPa", "sea_level_pressure", (980, 1040), "pressure"),
        ElementDef("wind_dir", "風向", "16方位", "wind_dir", (0, 16), "none", decimals=0,
                   note="1=北北東 … 16=北、0=静穏（風が吹いてくる方向）"),
        ElementDef("snowfall_24h", "24時間降雪量（気象庁算出）", "cm", "snowfall_24h", (0, 60), "snow", decimals=0,
                   note="気象庁が積雪深の増加から算出した降雪量"),
    ]
}

# 品質フラグ0（または旧スクリプト由来）を「信頼できる値」とする条件（SQL断片）
def reliable_sql(column: str, alias: str = "") -> str:
    p = f"{alias}." if alias else ""
    return (
        f"({p}{column} IS NOT NULL AND ({p}{column}_aq = 0 OR ({p}{column}_aq IS NULL AND {p}source != 'jma_map')))"
    )


def get_element(key: str) -> ElementDef:
    try:
        return ELEMENTS[key]
    except KeyError as exc:
        raise KeyError(f"未知の指標: {key}") from exc
