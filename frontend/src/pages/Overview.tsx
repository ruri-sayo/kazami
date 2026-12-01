import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import * as maplibregl from "maplibre-gl";
import type { GeoJSONSource, MapGeoJSONFeature } from "maplibre-gl";
import {
  addHours,
  api,
  fmtTime,
  fmtValue,
  fromInputValue,
  toInputValue,
  WIND_DIRS,
  type DailyMap,
  type ElementDef,
  type Frames,
} from "../api";
import { useAppData } from "../App";
import { colorExpression, gradientCss, stops, type Stop } from "../colors";
import { href, replaceParams } from "../router";

// 地図に出す表示（観測要素＋派生表示）
interface View {
  key: string;
  label: string;
  unit: string;
  element: string; // frames で取る要素
  domain: [number, number];
  palette: string;
  decimals: number;
  kind: "value" | "freezing" | "wind" | "daily";
  note?: string;
  sizeByValue?: boolean;
}

const RANGES = [
  { hours: 24, label: "24時間" },
  { hours: 72, label: "72時間" },
  { hours: 168, label: "1週間" },
];
const SPEEDS = [0.5, 1, 2, 4];

const STATUS_TEXT: Record<string, string> = {
  o: "",
  q: "参考値（品質フラグが正常以外）",
  m: "値なし（欠測など）",
  n: "比較する時刻の値がありません",
  "-": "この地点では観測していません",
};

function buildViews(elements: ElementDef[]): View[] {
  const byKey = new Map(elements.map((e) => [e.key, e]));
  const v = (key: string, extra: Partial<View> = {}): View => {
    const e = byKey.get(key)!;
    return {
      key,
      label: e.label,
      unit: e.unit,
      element: key,
      domain: e.domain,
      palette: e.palette,
      decimals: e.decimals,
      kind: "value",
      note: e.note,
      ...extra,
    };
  };
  const temp = byKey.get("temp")!;
  return [
    v("temp"),
    v("snow_depth"),
    v("precip_1h", { sizeByValue: true }),
    v("temp_diff_24h"),
    v("snow_diff_24h"),
    v("temp_diff_1h"),
    { ...v("wind_speed"), key: "wind", label: "風向・風速", kind: "wind", note: "矢印は風が吹いていく向き（色は風速）" },
    { key: "freezing", label: "氷点下の地点", unit: "℃", element: "temp", domain: temp.domain, palette: "temp", decimals: 1, kind: "freezing", note: "気温0℃未満を青で表示" },
    { key: "gust_daily", label: "日最大瞬間風速（日別）", unit: "m/s", element: "gust", domain: [0, 30], palette: "gust", decimals: 1, kind: "daily", note: "気象庁の日別値（10分ごとの観測から求めた日最大）" },
    v("precip_24h", { sizeByValue: true }),
    v("snowfall_24h"),
    v("humidity"),
    v("sun_1h"),
    v("sea_level_pressure"),
  ];
}

function arrowImage(): ImageData {
  const size = 32;
  const canvas = document.createElement("canvas");
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext("2d")!;
  ctx.fillStyle = "#ffffff";
  ctx.beginPath();
  ctx.moveTo(16, 2);
  ctx.lineTo(26, 18);
  ctx.lineTo(19, 16);
  ctx.lineTo(19, 30);
  ctx.lineTo(13, 30);
  ctx.lineTo(13, 16);
  ctx.lineTo(6, 18);
  ctx.closePath();
  ctx.fill();
  return ctx.getImageData(0, 0, size, size);
}

export function Overview({ params }: { params: URLSearchParams }) {
  const { meta, stations, stationById } = useAppData();
  const views = useMemo(() => buildViews(meta.elements), [meta.elements]);
  const [viewKey, setViewKey] = useState(params.get("view") ?? "temp");
  const view = views.find((v) => v.key === viewKey) ?? views[0];
  const [rangeHours, setRangeHours] = useState(Number(params.get("range")) || 24);
  const [anchor, setAnchor] = useState<string | null>(params.get("t") ?? meta.latest_time);
  const [frames, setFrames] = useState<Frames | null>(null);
  const [dirs, setDirs] = useState<Frames | null>(null);
  const [daily, setDaily] = useState<DailyMap | null>(null);
  const [dailyDate, setDailyDate] = useState<string | null>(params.get("date"));
  const [index, setIndex] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);
  const container = useRef<HTMLDivElement>(null);
  const [mapReady, setMapReady] = useState(false);
  const popup = useRef<maplibregl.Popup | null>(null);

  const colorStops: Stop[] = useMemo(() => stops(view.palette, view.domain), [view]);

  // ---------------------------------------------------------------- データ取得
  useEffect(() => {
    if (view.kind === "daily") {
      setLoading(true);
      api<DailyMap>("daily-map", { field: view.element, date: dailyDate ?? undefined })
        .then((d) => {
          setDaily(d);
          setError(d.date ? null : "日別値はまだ取得されていません（毎日0時台に前日分を取得します）");
        })
        .catch((e: Error) => setError(e.message))
        .finally(() => setLoading(false));
      return;
    }
    if (!anchor) return;
    setLoading(true);
    setPlaying(false);
    const start = addHours(anchor, -(rangeHours - 1));
    const requests: Promise<Frames>[] = [api<Frames>("frames", { element: view.element, start, end: anchor })];
    if (view.kind === "wind") requests.push(api<Frames>("frames", { element: "wind_dir", start, end: anchor }));
    Promise.all(requests)
      .then(([f, d]) => {
        setFrames(f);
        setDirs(d ?? null);
        setIndex(f.times.length - 1);
        setError(null);
      })
      .catch((e: Error) => setError(e.message))
      .finally(() => setLoading(false));
  }, [view, anchor, rangeHours, dailyDate]);

  useEffect(() => {
    replaceParams("overview", {
      view: view.key,
      range: String(rangeHours),
      t: anchor && anchor !== meta.latest_time ? anchor : undefined,
      date: view.kind === "daily" ? (dailyDate ?? undefined) : undefined,
    });
  }, [view, rangeHours, anchor, dailyDate, meta.latest_time]);

  // ---------------------------------------------------------------- 再生
  useEffect(() => {
    if (!playing || !frames) return;
    const timer = window.setInterval(() => {
      setIndex((i) => (i + 1) % frames.times.length);
    }, 1000 / speed);
    return () => window.clearInterval(timer);
  }, [playing, speed, frames]);

  // ---------------------------------------------------------------- 地図
  useEffect(() => {
    if (!container.current) return;
    const map = new maplibregl.Map({
      container: container.current,
      style: {
        version: 8,
        sources: {
          gsi: {
            type: "raster",
            tiles: ["https://cyberjapandata.gsi.go.jp/xyz/pale/{z}/{x}/{y}.png"],
            tileSize: 256,
            minzoom: 2,
            maxzoom: 18,
            attribution: '<a href="https://maps.gsi.go.jp/development/ichiran.html" target="_blank" rel="noreferrer">地理院タイル</a>',
          },
        },
        layers: [{ id: "gsi", type: "raster", source: "gsi" }],
      },
      center: [137.5, 38.2],
      zoom: 4.3,
      minZoom: 3,
      maxZoom: 12,
      attributionControl: { compact: true },
    });
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    map.on("load", () => {
      map.addImage("arrow", arrowImage(), { sdf: true });
      map.addSource("obs", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      map.addLayer({
        id: "obs-missing",
        type: "circle",
        source: "obs",
        filter: ["in", ["get", "s"], ["literal", ["m", "n"]]],
        paint: {
          "circle-radius": ["interpolate", ["linear"], ["zoom"], 4, 2.5, 9, 6],
          "circle-color": "rgba(0,0,0,0)",
          "circle-stroke-color": "#8a8f98",
          "circle-stroke-width": 1.2,
        },
      });
      map.addLayer({
        id: "obs-circle",
        type: "circle",
        source: "obs",
        filter: ["in", ["get", "s"], ["literal", ["o", "q"]]],
        paint: {
          "circle-radius": ["interpolate", ["linear"], ["zoom"], 4, 3.2, 9, 8],
          "circle-color": "#888",
          "circle-stroke-color": ["case", ["==", ["get", "s"], "q"], "#111", "rgba(255,255,255,0.8)"],
          "circle-stroke-width": ["case", ["==", ["get", "s"], "q"], 1.5, 0.6],
        },
      });
      map.addLayer({
        id: "obs-wind",
        type: "symbol",
        source: "obs",
        filter: ["all", ["==", ["get", "s"], "o"], [">", ["get", "d"], 0]],
        layout: {
          "icon-image": "arrow",
          "icon-size": ["interpolate", ["linear"], ["zoom"], 4, 0.4, 9, 0.85],
          "icon-rotate": ["+", ["*", ["get", "d"], 22.5], 180],
          "icon-rotation-alignment": "map",
          "icon-allow-overlap": true,
          visibility: "none",
        },
        paint: { "icon-color": "#888", "icon-halo-color": "rgba(40,40,40,0.75)", "icon-halo-width": 1.2 },
      });
      setMapReady(true);
    });
    mapRef.current = map;
    return () => {
      map.remove();
      mapRef.current = null;
      setMapReady(false);
    };
  }, []);

  // 表示の切り替え（色・大きさ・レイヤー）
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;
    const isWind = view.kind === "wind";
    map.setLayoutProperty("obs-wind", "visibility", isWind ? "visible" : "none");
    const color =
      view.kind === "freezing"
        ? ["case", ["<", ["get", "v"], 0], "#2f5fb3", "#d9d9d9"]
        : colorExpression(colorStops);
    map.setPaintProperty("obs-wind", "icon-color", color as never);
    map.setPaintProperty("obs-circle", "circle-color", color as never);
    // 風: 静穏（d=0）だけ円で描く
    map.setFilter(
      "obs-circle",
      isWind
        ? ["all", ["in", ["get", "s"], ["literal", ["o", "q"]]], ["any", ["==", ["get", "d"], 0], ["==", ["get", "s"], "q"]]]
        : ["in", ["get", "s"], ["literal", ["o", "q"]]],
    );
    const radius = view.sizeByValue
      ? ["interpolate", ["linear"], ["zoom"],
          4, ["interpolate", ["linear"], ["get", "v"], 0, 1.8, 1, 3, 10, 6, 50, 12],
          9, ["interpolate", ["linear"], ["get", "v"], 0, 4, 1, 6, 10, 11, 50, 20]]
      : ["interpolate", ["linear"], ["zoom"], 4, 3.2, 9, 8];
    map.setPaintProperty("obs-circle", "circle-radius", radius as never);
  }, [view, colorStops, mapReady]);

  // 今のフレームを地図に流し込む
  const current = useMemo(() => {
    const ids = view.kind === "daily" ? daily?.station_ids : frames?.station_ids;
    if (!ids) return null;
    const values = view.kind === "daily" ? daily!.values : frames!.values[index] ?? [];
    const status = view.kind === "daily" ? daily!.status : frames!.status[index] ?? "";
    const dirValues = dirs?.values[index] ?? null;
    let shown = 0;
    let missing = 0;
    const features = [];
    for (let j = 0; j < ids.length; j++) {
      const s = status[j] ?? "-";
      if (s === "-") continue;
      const st = stationById.get(ids[j]);
      if (!st) continue;
      if (s === "o" || s === "q") shown++;
      else missing++;
      features.push({
        type: "Feature" as const,
        geometry: { type: "Point" as const, coordinates: [st.lon, st.lat] },
        properties: { id: ids[j], v: values[j] ?? 0, s, d: dirValues ? (dirValues[j] ?? -1) : -1 },
      });
    }
    return { features, shown, missing };
  }, [frames, dirs, daily, index, view.kind, stationById]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady || !current) return;
    (map.getSource("obs") as GeoJSONSource).setData({ type: "FeatureCollection", features: current.features });
  }, [current, mapReady]);

  const currentTime = view.kind === "daily" ? null : (frames?.times[index] ?? null);

  // ---------------------------------------------------------------- 地点クリック
  const showPopup = useCallback(
    async (feature: MapGeoJSONFeature) => {
      const map = mapRef.current;
      if (!map) return;
      const id = feature.properties.id as string;
      const st = stationById.get(id);
      const coords = (feature.geometry as unknown as { coordinates: [number, number] }).coordinates;
      const s = feature.properties.s as string;
      const v = feature.properties.v as number;
      const valueText = s === "o" || s === "q" ? `${fmtValue(v, view.decimals)} ${view.unit}` : "—";
      const el = document.createElement("div");
      el.className = "popup";
      const head = `<strong>${st?.name_ja ?? id}</strong> <small>${st?.area_name ?? ""}・${id}${st?.alt_m != null ? `・標高${st.alt_m}m` : ""}</small>`;
      const when = view.kind === "daily" ? `${daily?.date ?? ""}（日別）` : fmtTime(currentTime);
      el.innerHTML = `${head}<div>${when}</div><div class="popup-value">${view.label}: ${valueText}</div>${
        STATUS_TEXT[s] ? `<div class="popup-note">${STATUS_TEXT[s]}</div>` : ""
      }<div class="popup-more">…</div><a href="${href("station", { ids: id })}">地点の詳細へ →</a>`;
      popup.current?.remove();
      popup.current = new maplibregl.Popup({ maxWidth: "280px" }).setLngLat(coords).setDOMContent(el).addTo(map);
      if (currentTime) {
        try {
          const res = await api<{ observation: Record<string, number | null | string> }>(`station/${id}/at`, { time: currentTime });
          const o = res.observation;
          const parts: string[] = [];
          const add = (label: string, key: string, unit: string, d = 1) => {
            if (o[`${key}_aq`] !== null && o[`${key}_aq`] !== undefined)
              parts.push(`${label} ${o[key] === null ? "欠測" : `${fmtValue(o[key] as number, d)}${unit}`}`);
          };
          add("気温", "temp", "℃");
          add("積雪", "snow_depth", "cm", 0);
          add("降水", "precip_1h", "mm");
          add("風速", "wind_speed", "m/s");
          if (typeof o.wind_dir === "number") parts.push(`風向 ${WIND_DIRS[o.wind_dir] ?? "—"}`);
          el.querySelector(".popup-more")!.textContent = parts.join("／") || "この時刻の観測なし";
        } catch {
          el.querySelector(".popup-more")!.textContent = "";
        }
      } else if (view.kind === "daily" && daily) {
        const j = daily.station_ids.indexOf(id);
        const ex = daily.extra[j];
        el.querySelector(".popup-more")!.textContent = ex
          ? `起時 ${ex.time ?? "—"}${ex.dir ? `・風向 ${WIND_DIRS[ex.dir]}` : ""}`
          : "";
      }
    },
    [stationById, view, currentTime, daily],
  );

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;
    const layers = ["obs-circle", "obs-missing", "obs-wind"];
    const onClick = (e: maplibregl.MapLayerMouseEvent) => {
      if (e.features?.[0]) void showPopup(e.features[0]);
    };
    const enter = () => (map.getCanvas().style.cursor = "pointer");
    const leave = () => (map.getCanvas().style.cursor = "");
    for (const l of layers) {
      map.on("click", l, onClick);
      map.on("mouseenter", l, enter);
      map.on("mouseleave", l, leave);
    }
    return () => {
      for (const l of layers) {
        map.off("click", l, onClick);
        map.off("mouseenter", l, enter);
        map.off("mouseleave", l, leave);
      }
    };
  }, [mapReady, showPopup]);

  // ---------------------------------------------------------------- 画面
  const nFrames = frames?.times.length ?? 0;
  const step = (delta: number) => {
    setPlaying(false);
    const next = index + delta;
    if (next >= 0 && next < nFrames) setIndex(next);
    else if (currentTime) {
      // 範囲外は表示範囲ごと動かす
      const target = addHours(currentTime, delta);
      if (meta.latest_time && new Date(target) > new Date(meta.latest_time)) return;
      setAnchor(delta > 0 ? target : addHours(target, rangeHours - 1));
    }
  };

  return (
    <div className="overview">
      <div className="toolbar">
        <label>
          表示
          <select value={view.key} onChange={(e) => setViewKey(e.target.value)}>
            {views.map((v) => (
              <option key={v.key} value={v.key}>
                {v.label}
              </option>
            ))}
          </select>
        </label>
        <span className="toolbar-time">
          {view.kind === "daily" ? `${daily?.date ?? "—"}（日別値）` : fmtTime(currentTime, true)}
          {loading && <span className="spinner" aria-label="読み込み中" />}
        </span>
      </div>

      <div className="map-wrap">
        <div ref={container} className="map" />
        <div className="legend">
          <div className="legend-title">
            {view.label}（{view.unit}）
          </div>
          {view.kind === "freezing" ? (
            <div className="legend-cats">
              <span><i style={{ background: "#2f5fb3" }} />0℃未満</span>
              <span><i style={{ background: "#d9d9d9" }} />0℃以上</span>
            </div>
          ) : (
            <>
              <div className="legend-bar" style={{ background: gradientCss(colorStops) }} />
              <div className="legend-scale">
                <span>{view.domain[0]}</span>
                <span>{(view.domain[0] + view.domain[1]) / 2}</span>
                <span>{view.domain[1]}</span>
              </div>
            </>
          )}
          <div className="legend-cats">
            <span><i className="hollow" />値なし・比較不可</span>
            <span><i className="q" />参考値</span>
          </div>
          {current && (
            <div className="legend-count">
              表示 {current.shown} 地点・値なし {current.missing} 地点（未観測は非表示）
            </div>
          )}
          {view.note && <div className="legend-note">{view.note}</div>}
        </div>
      </div>
      {error && <div className="error">{error}</div>}

      {view.kind === "daily" ? (
        <div className="timeline">
          <label>
            日付
            <input
              type="date"
              value={dailyDate ?? daily?.date ?? ""}
              min={meta.daily_range[0] ?? undefined}
              max={meta.daily_range[1] ?? undefined}
              onChange={(e) => setDailyDate(e.target.value || null)}
            />
          </label>
        </div>
      ) : (
        <div className="timeline">
          <input
            className="slider"
            type="range"
            min={0}
            max={Math.max(0, nFrames - 1)}
            value={index}
            onChange={(e) => {
              setPlaying(false);
              setIndex(Number(e.target.value));
            }}
            aria-label="時刻"
          />
          <div className="timeline-row">
            <div className="seg">
              {RANGES.map((r) => (
                <button key={r.hours} className={rangeHours === r.hours ? "on" : ""} onClick={() => setRangeHours(r.hours)}>
                  {r.label}
                </button>
              ))}
            </div>
            <div className="seg">
              <button onClick={() => step(-1)} aria-label="1時間前">◀ 1h</button>
              <button className="play" onClick={() => setPlaying((p) => !p)} aria-label={playing ? "停止" : "再生"}>
                {playing ? "❚❚ 停止" : "▶ 再生"}
              </button>
              <button onClick={() => step(1)} aria-label="1時間後">1h ▶</button>
            </div>
            <div className="seg">
              {SPEEDS.map((s) => (
                <button key={s} className={speed === s ? "on" : ""} onClick={() => setSpeed(s)}>
                  ×{s}
                </button>
              ))}
            </div>
            <label className="jump">
              日時
              <input
                type="datetime-local"
                step={3600}
                value={currentTime ? toInputValue(currentTime) : ""}
                min={meta.earliest_time ? toInputValue(meta.earliest_time) : undefined}
                max={meta.latest_time ? toInputValue(meta.latest_time) : undefined}
                onChange={(e) => e.target.value && setAnchor(fromInputValue(e.target.value))}
              />
            </label>
            <button onClick={() => setAnchor(meta.latest_time)}>最新</button>
          </div>
          <div className="timeline-note">
            {frames && `${fmtTime(frames.times[0])} 〜 ${fmtTime(frames.times[nFrames - 1])}（${nFrames}時刻）`}
            。色の範囲は時刻によらず固定。
          </div>
        </div>
      )}
      <p className="hint">地点をクリックすると値と詳細へのリンクを表示します。全 {stations.filter((s) => s.active).length} 地点。</p>
    </div>
  );
}
