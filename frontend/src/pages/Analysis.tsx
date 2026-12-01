import { useEffect, useMemo, useState } from "react";
import { api, fmtTime, fromInputValue, toInputValue, type ElementDef, type Heatmap } from "../api";
import { useAppData } from "../App";
import { Chart, type ChartOption } from "../components/Chart";
import { HOKKAIDO_11, StationPicker } from "../components/StationPicker";
import { SERIES_COLORS, stops } from "../colors";
import { replaceParams } from "../router";

interface Scatter {
  x: string;
  y: string;
  time: string;
  n: number;
  points: { station_id: string; name: string; region: string | null; x: number; y: number }[];
  fit?: { slope: number; intercept: number; r: number };
}
interface Histogram {
  element: string;
  time: string;
  n: number;
  mean?: number;
  median?: number;
  bins: { from: number; to: number; count: number }[];
}
interface Boxplot {
  element: string;
  time: string;
  groups: { region: string; n: number; min: number; q1: number; median: number; q3: number; max: number }[];
}
interface Correlation {
  element: string;
  station_ids: string[];
  names: string[];
  matrix: (number | null)[][];
  pairs: number[][];
  method: string;
}

const HEAT_HOURS = [
  { hours: 24, label: "24時間" },
  { hours: 72, label: "72時間" },
  { hours: 168, label: "7日" },
  { hours: 336, label: "14日" },
  { hours: 744, label: "31日" },
];

const SNAPSHOT_ELEMENTS = ["temp", "snow_depth", "precip_24h", "temp_diff_24h", "snow_diff_24h", "wind_speed", "humidity", "sea_level_pressure"];

function useError() {
  const [error, setError] = useState<string | null>(null);
  return { error, setError, catcher: (e: Error) => setError(e.message) };
}

function ElementSelect({ elements, value, onChange, only }: { elements: ElementDef[]; value: string; onChange: (v: string) => void; only?: string[] }) {
  const list = elements.filter((e) => e.key !== "wind_dir" && (!only || only.includes(e.key)));
  return (
    <select value={value} onChange={(e) => onChange(e.target.value)}>
      {list.map((e) => (
        <option key={e.key} value={e.key}>
          {e.label}
        </option>
      ))}
    </select>
  );
}

// ---------------------------------------------------------------- ヒートマップ

function HeatmapSection({ params }: { params: URLSearchParams }) {
  const { meta, stations } = useAppData();
  const [mode, setMode] = useState(params.get("hm") ?? "lat");
  const [element, setElement] = useState(params.get("he") ?? "temp");
  const [hours, setHours] = useState(Number(params.get("hh")) || 168);
  const [bin, setBin] = useState(1);
  const [agg, setAgg] = useState("mean");
  const [ids, setIds] = useState<string[]>(HOKKAIDO_11);
  const [data, setData] = useState<Heatmap | null>(null);
  const { error, setError, catcher } = useError();
  const el = meta.elements.find((e) => e.key === element)!;

  useEffect(() => {
    replaceParams("analysis", { hm: mode, he: element, hh: String(hours) });
  }, [mode, element, hours]);

  useEffect(() => {
    if (mode === "station" && ids.length === 0) return setData(null);
    api<Heatmap>("analysis/heatmap", { element, mode, hours, bin, agg, stations: mode === "station" ? ids.join(",") : undefined })
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch(catcher);
  }, [mode, element, hours, bin, agg, ids]); // eslint-disable-line react-hooks/exhaustive-deps

  const option = useMemo<ChartOption | null>(() => {
    if (!data) return null;
    const cells: [number, number, number | null][] = [];
    data.values.forEach((row, y) => row.forEach((v, x) => cells.push([x, y, v])));
    const colors = stops(el.palette, el.domain).map((s) => s[1]);
    return {
      animation: false,
      grid: { left: mode === "station" ? 72 : 96, right: 16, top: 8, bottom: 72 },
      tooltip: {
        formatter: (p: { data: [number, number, number | null] }) => {
          const [x, y, v] = p.data;
          const count = data.counts ? `（${data.counts[y][x]} 地点）` : "";
          return `${data.rows[y]}<br/>${fmtTime(data.times[x])}<br/>${v === null ? "値なし" : `${v} ${el.unit}`}${count}`;
        },
      },
      xAxis: {
        type: "category",
        data: data.times.map((t) => fmtTime(t)),
        axisLabel: { fontSize: 10, hideOverlap: true },
      },
      yAxis: { type: "category", data: data.rows, inverse: true, axisLabel: { fontSize: 10 } },
      visualMap: {
        min: el.domain[0],
        max: el.domain[1],
        calculable: false,
        orient: "horizontal",
        left: "center",
        bottom: 0,
        itemHeight: 240,
        itemWidth: 10,
        inRange: { color: colors },
        text: [`${el.domain[1]} ${el.unit}`, `${el.domain[0]}`],
        textStyle: { fontSize: 10 },
      },
      series: [{ type: "heatmap", data: cells.filter((c) => c[2] !== null), progressive: 0 }],
    };
  }, [data, el, mode]);

  const height = data ? Math.max(220, Math.min(900, data.rows.length * (mode === "station" ? 22 : 16) + 90)) : 240;

  return (
    <section className="card">
      <h2>時間×空間ヒートマップ</h2>
      <div className="toolbar">
        <div className="seg">
          {[
            ["lat", "緯度帯"],
            ["lon", "経度帯"],
            ["station", "地点"],
          ].map(([k, label]) => (
            <button key={k} className={mode === k ? "on" : ""} onClick={() => setMode(k)}>
              {label}
            </button>
          ))}
        </div>
        <label>
          要素 <ElementSelect elements={meta.elements} value={element} onChange={setElement} />
        </label>
        <div className="seg">
          {HEAT_HOURS.map((h) => (
            <button key={h.hours} className={hours === h.hours ? "on" : ""} onClick={() => setHours(h.hours)}>
              {h.label}
            </button>
          ))}
        </div>
        {mode !== "station" && (
          <>
            <label>
              帯の幅
              <select value={bin} onChange={(e) => setBin(Number(e.target.value))}>
                {[0.5, 1, 2].map((b) => (
                  <option key={b} value={b}>
                    {b}°
                  </option>
                ))}
              </select>
            </label>
            <label>
              集計
              <select value={agg} onChange={(e) => setAgg(e.target.value)}>
                <option value="mean">平均</option>
                <option value="median">中央値</option>
              </select>
            </label>
          </>
        )}
      </div>
      {mode === "station" && <StationPicker stations={stations} selected={ids} onChange={setIds} max={60} />}
      {error && <div className="error">{error}</div>}
      {option && <Chart option={option} height={height} />}
      {data && <p className="note">集計方法: {data.method}。空白は値なし。</p>}
    </section>
  );
}

// ---------------------------------------------------------------- 時刻を共有する断面解析

function ScatterSection({ time }: { time: string | null }) {
  const [x, setX] = useState("alt");
  const [y, setY] = useState("temp");
  const [data, setData] = useState<Scatter | null>(null);
  const { error, setError, catcher } = useError();

  useEffect(() => {
    if (x === "temp" && y === "temp") return;
    api<Scatter>("analysis/scatter", { x, y, time })
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch(catcher);
  }, [x, y, time]); // eslint-disable-line react-hooks/exhaustive-deps

  const option = useMemo<ChartOption | null>(() => {
    if (!data) return null;
    const xLabel = data.x === "alt" ? "標高 (m)" : "気温 (℃)";
    const yLabel = data.y === "temp" ? "気温 (℃)" : "積雪深 (cm)";
    const regions = [...new Set(data.points.map((p) => p.region ?? "不明"))];
    const series: unknown[] = regions.map((r, i) => ({
      name: r,
      type: "scatter",
      symbolSize: 5,
      itemStyle: { color: SERIES_COLORS[i % SERIES_COLORS.length], opacity: 0.75 },
      data: data.points.filter((p) => (p.region ?? "不明") === r).map((p) => ({ value: [p.x, p.y], name: p.name })),
    }));
    if (data.fit) {
      const xs = data.points.map((p) => p.x);
      const lo = Math.min(...xs);
      const hi = Math.max(...xs);
      series.push({
        name: "回帰直線",
        type: "line",
        showSymbol: false,
        lineStyle: { color: "#333", type: "dashed", width: 1 },
        data: [
          [lo, data.fit.intercept + data.fit.slope * lo],
          [hi, data.fit.intercept + data.fit.slope * hi],
        ],
        tooltip: { show: false },
      });
    }
    return {
      animation: false,
      grid: { left: 52, right: 16, top: 48, bottom: 40 },
      legend: { top: 0, type: "scroll", textStyle: { fontSize: 10 } },
      tooltip: { formatter: (p: { data: { name: string; value: [number, number] } }) => `${p.data.name}<br/>${xLabel}: ${p.data.value[0]}<br/>${yLabel}: ${p.data.value[1]}` },
      xAxis: { type: "value", name: xLabel, nameLocation: "middle", nameGap: 24, scale: true, min: data.x === "alt" ? 0 : undefined },
      yAxis: { type: "value", name: yLabel, scale: true },
      series,
    };
  }, [data]);

  return (
    <section className="card">
      <h2>散布図</h2>
      <div className="toolbar">
        <label>
          横軸
          <select value={x} onChange={(e) => setX(e.target.value)}>
            <option value="alt">標高</option>
            <option value="temp">気温</option>
          </select>
        </label>
        <label>
          縦軸
          <select value={y} onChange={(e) => setY(e.target.value)}>
            <option value="temp">気温</option>
            <option value="snow_depth">積雪深</option>
          </select>
        </label>
      </div>
      {x === "temp" && y === "temp" && <p className="empty">横軸と縦軸が同じです。</p>}
      {error && <div className="error">{error}</div>}
      {option && <Chart option={option} height={320} />}
      {data && (
        <p className="note">
          {fmtTime(data.time, true)}・{data.n} 地点（両方に値がある地点のみ）。
          {data.fit && ` 最小二乗の回帰: 傾き ${data.x === "alt" ? `${(data.fit.slope * 100).toFixed(2)} /100m` : data.fit.slope.toFixed(2)}、相関係数 r = ${data.fit.r.toFixed(2)}。地域差などの影響を含む単純な回帰です。`}
        </p>
      )}
    </section>
  );
}

function HistogramSection({ time }: { time: string | null }) {
  const { meta } = useAppData();
  const [element, setElement] = useState("temp");
  const [binWidth, setBinWidth] = useState(1);
  const [data, setData] = useState<Histogram | null>(null);
  const { error, setError, catcher } = useError();
  const el = meta.elements.find((e) => e.key === element)!;

  useEffect(() => {
    api<Histogram>("analysis/histogram", { element, time, bin_width: binWidth })
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch(catcher);
  }, [element, time, binWidth]); // eslint-disable-line react-hooks/exhaustive-deps

  const option = useMemo<ChartOption | null>(() => {
    if (!data || data.n === 0) return null;
    return {
      animation: false,
      grid: { left: 44, right: 16, top: 16, bottom: 48 },
      tooltip: { trigger: "axis" },
      xAxis: { type: "category", data: data.bins.map((b) => `${b.from}〜`), name: el.unit, axisLabel: { fontSize: 10 } },
      yAxis: { type: "value", name: "地点数" },
      series: [{ type: "bar", data: data.bins.map((b) => b.count), itemStyle: { color: "#2f6db1" }, barCategoryGap: "4%" }],
    };
  }, [data, el]);

  return (
    <section className="card">
      <h2>ヒストグラム</h2>
      <div className="toolbar">
        <label>
          要素 <ElementSelect elements={meta.elements} value={element} onChange={setElement} only={SNAPSHOT_ELEMENTS} />
        </label>
        <label>
          階級幅
          <select value={binWidth} onChange={(e) => setBinWidth(Number(e.target.value))}>
            {[0.5, 1, 2, 5, 10].map((b) => (
              <option key={b} value={b}>
                {b} {el.unit}
              </option>
            ))}
          </select>
        </label>
      </div>
      {error && <div className="error">{error}</div>}
      {option ? <Chart option={option} height={280} /> : data && <p className="empty">この時刻の値がありません。</p>}
      {data && data.n > 0 && (
        <p className="note">
          {fmtTime(data.time, true)}・{data.n} 地点。平均 {data.mean} {el.unit}、中央値 {data.median} {el.unit}（観測点の単純集計）。
        </p>
      )}
    </section>
  );
}

function BoxplotSection({ time }: { time: string | null }) {
  const { meta } = useAppData();
  const [element, setElement] = useState("temp");
  const [data, setData] = useState<Boxplot | null>(null);
  const { error, setError, catcher } = useError();
  const el = meta.elements.find((e) => e.key === element)!;

  useEffect(() => {
    api<Boxplot>("analysis/boxplot", { element, time })
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch(catcher);
  }, [element, time]); // eslint-disable-line react-hooks/exhaustive-deps

  const option = useMemo<ChartOption | null>(() => {
    if (!data || data.groups.length === 0) return null;
    return {
      animation: false,
      grid: { left: 48, right: 16, top: 16, bottom: 56 },
      tooltip: {
        formatter: (p: { dataIndex: number }) => {
          const g = data.groups[p.dataIndex];
          return `${g.region}（${g.n} 地点）<br/>最大 ${g.max}<br/>75% ${g.q3.toFixed(1)}<br/>中央 ${g.median.toFixed(1)}<br/>25% ${g.q1.toFixed(1)}<br/>最小 ${g.min}`;
        },
      },
      xAxis: { type: "category", data: data.groups.map((g) => `${g.region}\n(${g.n})`), axisLabel: { fontSize: 10, interval: 0 } },
      yAxis: { type: "value", name: el.unit, scale: true },
      series: [
        {
          type: "boxplot",
          data: data.groups.map((g) => [g.min, g.q1, g.median, g.q3, g.max]),
          itemStyle: { color: "#d6e6f2", borderColor: "#2f6db1" },
        },
      ],
    };
  }, [data, el]);

  return (
    <section className="card">
      <h2>地方別の分布（箱ひげ図）</h2>
      <div className="toolbar">
        <label>
          要素 <ElementSelect elements={meta.elements} value={element} onChange={setElement} only={SNAPSHOT_ELEMENTS} />
        </label>
      </div>
      {error && <div className="error">{error}</div>}
      {option ? <Chart option={option} height={300} /> : data && <p className="empty">この時刻の値がありません。</p>}
      <p className="note">ひげは最小〜最大（外れ値の除外なし）。地方区分は予報区の地方（観測所番号の上2桁から割当）。括弧内は地点数。</p>
    </section>
  );
}

function CorrelationSection() {
  const { meta, stations } = useAppData();
  const [ids, setIds] = useState<string[]>(HOKKAIDO_11.slice(0, 6));
  const [element, setElement] = useState("temp");
  const [hours, setHours] = useState(24 * 7);
  const [data, setData] = useState<Correlation | null>(null);
  const { error, setError, catcher } = useError();

  useEffect(() => {
    if (ids.length < 2) return setData(null);
    api<Correlation>("analysis/correlation", { stations: ids.join(","), element, hours })
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch(catcher);
  }, [ids, element, hours]); // eslint-disable-line react-hooks/exhaustive-deps

  const option = useMemo<ChartOption | null>(() => {
    if (!data) return null;
    const cells: [number, number, number | null][] = [];
    data.matrix.forEach((row, a) => row.forEach((v, b) => cells.push([b, a, v])));
    return {
      animation: false,
      grid: { left: 80, right: 16, top: 8, bottom: 80 },
      tooltip: {
        formatter: (p: { data: [number, number, number | null] }) => {
          const [b, a, v] = p.data;
          return `${data.names[a]} × ${data.names[b]}<br/>r = ${v ?? "—"}（${data.pairs[a][b]} 時刻）`;
        },
      },
      xAxis: { type: "category", data: data.names, axisLabel: { rotate: 45, fontSize: 10 } },
      yAxis: { type: "category", data: data.names, inverse: true, axisLabel: { fontSize: 10 } },
      visualMap: { min: -1, max: 1, show: false, inRange: { color: ["#2f6db1", "#f7f7f7", "#c0392b"] } },
      series: [
        {
          type: "heatmap",
          data: cells.filter((c) => c[2] !== null),
          label: { show: data.names.length <= 10, fontSize: 10, formatter: (p: { data: [number, number, number] }) => p.data[2].toFixed(2) },
        },
      ],
    };
  }, [data]);

  return (
    <section className="card">
      <h2>地点間の相関</h2>
      <StationPicker stations={stations} selected={ids} onChange={setIds} max={20} />
      <div className="toolbar">
        <label>
          要素 <ElementSelect elements={meta.elements} value={element} onChange={setElement} />
        </label>
        <div className="seg">
          {[
            [24 * 7, "7日"],
            [24 * 30, "30日"],
            [24 * 90, "90日"],
          ].map(([h, label]) => (
            <button key={h} className={hours === h ? "on" : ""} onClick={() => setHours(h as number)}>
              {label}
            </button>
          ))}
        </div>
      </div>
      {ids.length < 2 && <p className="empty">2地点以上を選んでください。</p>}
      {error && <div className="error">{error}</div>}
      {option && <Chart option={option} height={Math.max(260, ids.length * 34 + 100)} />}
      {data && <p className="note">{data.method}。期間内に保存されている時刻のみを使います。</p>}
    </section>
  );
}

export function Analysis({ params }: { params: URLSearchParams }) {
  const { meta } = useAppData();
  const [time, setTime] = useState<string | null>(null);
  const shown = time ?? meta.latest_time;
  return (
    <div className="page">
      <h1>解析</h1>
      <p className="hint">
        すべて本システムが保存した毎正時の値（品質フラグが正常のもの）から算出しています。気象庁の公式統計値ではありません。
      </p>
      <HeatmapSection params={params} />
      <div className="toolbar sticky">
        <label>
          断面解析の時刻
          <input
            type="datetime-local"
            step={3600}
            value={shown ? toInputValue(shown) : ""}
            max={meta.latest_time ? toInputValue(meta.latest_time) : undefined}
            onChange={(e) => setTime(e.target.value ? fromInputValue(e.target.value) : null)}
          />
        </label>
        <button onClick={() => setTime(null)}>最新</button>
      </div>
      <div className="grid-2">
        <ScatterSection time={time} />
        <HistogramSection time={time} />
      </div>
      <BoxplotSection time={time} />
      <CorrelationSection />
    </div>
  );
}
