import { useEffect, useMemo, useState } from "react";
import { addHours, api, fmtTime, jstParts, fmtValue, fromInputValue, toInputValue, WIND_DIRS, type DailyRow, type Timeseries } from "../api";
import { useAppData } from "../App";
import { Chart, type ChartOption } from "../components/Chart";
import { HOKKAIDO_11, StationPicker } from "../components/StationPicker";
import { SERIES_COLORS } from "../colors";
import { replaceParams } from "../router";

const RANGES: { key: string; label: string; hours: number }[] = [
  { key: "24h", label: "24時間", hours: 24 },
  { key: "72h", label: "72時間", hours: 72 },
  { key: "7d", label: "7日", hours: 168 },
  { key: "30d", label: "30日", hours: 720 },
];

const CHARTS = [
  { element: "temp", title: "気温", unit: "℃", type: "line" },
  { element: "snow_depth", title: "積雪深", unit: "cm", type: "line" },
  { element: "precip_1h", title: "降水量（1時間）", unit: "mm", type: "bar", cumulative: true },
  { element: "wind_speed", title: "風速（10分間平均）", unit: "m/s", type: "line" },
] as const;

/** 時間軸の目盛り（JST）。0時は日付、それ以外は時刻。 */
function axisTime(value: number): string {
  const p = jstParts(new Date(value).toISOString());
  return p.h === 0 && p.min === 0 ? `${p.m}/${p.d}` : `${String(p.h).padStart(2, "0")}:${String(p.min).padStart(2, "0")}`;
}

function movingAverage(values: (number | null)[], window: number): (number | null)[] {
  // 中心でなく後方移動平均。窓内の有効値が半分未満なら値なし。
  return values.map((_, i) => {
    if (i + 1 < window) return null;
    let sum = 0;
    let n = 0;
    for (let k = i - window + 1; k <= i; k++) {
      const v = values[k];
      if (v !== null && v !== undefined) {
        sum += v;
        n++;
      }
    }
    return n * 2 >= window ? Math.round((sum / n) * 10) / 10 : null;
  });
}

function cumulative(values: (number | null)[]): (number | null)[] {
  let total = 0;
  return values.map((v) => {
    if (v !== null) total += v;
    return Math.round(total * 10) / 10;
  });
}

export function StationPage({ params }: { params: URLSearchParams }) {
  const { meta, stationById, stations } = useAppData();
  const [ids, setIds] = useState<string[]>(() => {
    const fromUrl = (params.get("ids") ?? "").split(",").filter((id) => stationById.has(id));
    return fromUrl.length ? fromUrl : HOKKAIDO_11.slice(0, 3);
  });
  const [rangeKey, setRangeKey] = useState(params.get("range") ?? "72h");
  const [customStart, setCustomStart] = useState<string | null>(params.get("start"));
  const [customEnd, setCustomEnd] = useState<string | null>(params.get("end"));
  const [smooth, setSmooth] = useState(Number(params.get("ma")) || 0);
  const [data, setData] = useState<Record<string, Timeseries>>({});
  const [daily, setDaily] = useState<DailyRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const window_ = useMemo(() => {
    const end = rangeKey === "custom" && customEnd ? customEnd : meta.latest_time;
    if (!end) return null;
    const range = RANGES.find((r) => r.key === rangeKey);
    const start = rangeKey === "custom" && customStart ? customStart : addHours(end, -((range?.hours ?? 72) - 1));
    return { start, end };
  }, [rangeKey, customStart, customEnd, meta.latest_time]);

  useEffect(() => {
    replaceParams("station", {
      ids: ids.join(","),
      range: rangeKey,
      start: rangeKey === "custom" ? (customStart ?? undefined) : undefined,
      end: rangeKey === "custom" ? (customEnd ?? undefined) : undefined,
      ma: smooth ? String(smooth) : undefined,
    });
  }, [ids, rangeKey, customStart, customEnd, smooth]);

  useEffect(() => {
    if (!window_ || ids.length === 0) {
      setData({});
      return;
    }
    setLoading(true);
    Promise.all(
      CHARTS.map((c) =>
        api<Timeseries>("timeseries", { stations: ids.join(","), element: c.element, start: window_.start, end: window_.end }),
      ),
    )
      .then((results) => {
        setData(Object.fromEntries(results.map((r) => [r.element, r])));
        setError(null);
      })
      .catch((e: Error) => setError(e.message))
      .finally(() => setLoading(false));
  }, [ids, window_]);

  // 日別表は先頭の地点（最大31日）
  useEffect(() => {
    if (!window_ || ids.length === 0) {
      setDaily(null);
      return;
    }
    const endDate = window_.end.slice(0, 10);
    const startDate = addHours(window_.end, -24 * 30).slice(0, 10);
    const s = window_.start.slice(0, 10) > startDate ? window_.start.slice(0, 10) : startDate;
    api<{ days: DailyRow[] }>(`station/${ids[0]}/daily`, { start: s, end: endDate })
      .then((d) => setDaily(d.days.slice().reverse()))
      .catch(() => setDaily(null));
  }, [ids, window_]);

  const colorOf = (id: string) => SERIES_COLORS[ids.indexOf(id) % SERIES_COLORS.length];
  const nameOf = (id: string) => stationById.get(id)?.name_ja ?? id;

  const options = useMemo(() => {
    const out: Record<string, ChartOption | null> = {};
    for (const c of CHARTS) {
      const ts = data[c.element];
      if (!ts) {
        out[c.element] = null;
        continue;
      }
      const observing = ts.series.filter((s) => s.status.replace(/-/g, "").length > 0);
      if (observing.length === 0) {
        out[c.element] = null;
        continue;
      }
      const series: unknown[] = [];
      for (const s of observing) {
        const values = smooth && c.type === "line" ? movingAverage(s.values, smooth) : s.values;
        series.push({
          name: nameOf(s.station_id),
          type: c.type,
          data: ts.times.map((t, i) => [t, values[i]]),
          showSymbol: false,
          connectNulls: false, // 欠測は線をつながない
          lineStyle: { width: 1.6 },
          itemStyle: { color: colorOf(s.station_id) },
          barMaxWidth: 8,
          emphasis: { focus: "series" },
        });
        if (c.type === "bar" && "cumulative" in c && c.cumulative) {
          const cum = cumulative(s.values);
          series.push({
            name: `${nameOf(s.station_id)}（累積）`,
            type: "line",
            yAxisIndex: 1,
            data: ts.times.map((t, i) => [t, cum[i]]),
            showSymbol: false,
            lineStyle: { width: 1.2, type: "dashed" },
            itemStyle: { color: colorOf(s.station_id) },
          });
        }
      }
      const yAxis: unknown[] = [{ type: "value", name: c.unit, scale: c.element === "temp", splitLine: { lineStyle: { color: "#e6e9ee" } } }];
      if (c.type === "bar") yAxis.push({ type: "value", name: "累積 mm", splitLine: { show: false } });
      out[c.element] = {
        animation: false,
        grid: { left: 48, right: c.type === "bar" ? 56 : 20, top: 36, bottom: 56 },
        legend: { top: 0, type: "scroll", textStyle: { fontSize: 11 }, data: observing.map((s) => nameOf(s.station_id)) },
        tooltip: {
          trigger: "axis",
          valueFormatter: (v: number | null) => (v === null || v === undefined ? "欠測/なし" : `${v} ${c.unit}`),
        },
        xAxis: { type: "time", axisLabel: { hideOverlap: true, formatter: axisTime } },
        yAxis,
        dataZoom: [{ type: "inside" }, { type: "slider", height: 16, bottom: 8 }],
        series,
      };
    }
    return out;
  }, [data, smooth, ids]); // eslint-disable-line react-hooks/exhaustive-deps

  const unobserved = (element: string) =>
    data[element]?.series.filter((s) => s.status.replace(/-/g, "").length === 0).map((s) => nameOf(s.station_id)) ?? [];

  return (
    <div className="page">
      <h1>地点別</h1>
      <StationPicker stations={stations} selected={ids} onChange={setIds} />
      <div className="toolbar">
        <div className="seg">
          {RANGES.map((r) => (
            <button key={r.key} className={rangeKey === r.key ? "on" : ""} onClick={() => setRangeKey(r.key)}>
              {r.label}
            </button>
          ))}
          <button className={rangeKey === "custom" ? "on" : ""} onClick={() => {
            if (window_) {
              setCustomStart(window_.start);
              setCustomEnd(window_.end);
            }
            setRangeKey("custom");
          }}>
            期間指定
          </button>
        </div>
        {rangeKey === "custom" && (
          <span className="custom-range">
            <input type="datetime-local" step={3600} value={customStart ? toInputValue(customStart) : ""}
              onChange={(e) => e.target.value && setCustomStart(fromInputValue(e.target.value))} />
            〜
            <input type="datetime-local" step={3600} value={customEnd ? toInputValue(customEnd) : ""}
              onChange={(e) => e.target.value && setCustomEnd(fromInputValue(e.target.value))} />
          </span>
        )}
        <label>
          移動平均
          <select value={smooth} onChange={(e) => setSmooth(Number(e.target.value))}>
            <option value={0}>なし</option>
            <option value={3}>3時間</option>
            <option value={6}>6時間</option>
            <option value={24}>24時間</option>
          </select>
        </label>
        {loading && <span className="spinner" aria-label="読み込み中" />}
      </div>
      {window_ && (
        <p className="hint">
          {fmtTime(window_.start, true)} 〜 {fmtTime(window_.end, true)}（JST・毎正時）。欠測の時間帯は線をつなぎません。
          {smooth > 0 && ` 線グラフは後方${smooth}時間移動平均（窓内の有効値が半分未満なら値なし）。`}
        </p>
      )}
      {error && <div className="error">{error}</div>}
      {ids.length === 0 && <p className="empty">地点を追加してください。</p>}

      <div className="charts">
        {CHARTS.map((c) => (
          <section key={c.element} className="card">
            <h2>{c.title}</h2>
            {options[c.element] ? <Chart option={options[c.element]!} height={260} /> : <p className="empty">選択した地点はこの要素を観測していません。</p>}
            {unobserved(c.element).length > 0 && options[c.element] && (
              <p className="note">観測なし: {unobserved(c.element).join("、")}</p>
            )}
          </section>
        ))}
      </div>

      {daily && ids[0] && (
        <section className="card">
          <h2>日別値 — {nameOf(ids[0])}</h2>
          <p className="note">
            日界は気象庁と同じ 1時〜24時。「毎正時から」は本システムが保存した毎正時の値から算出（正時以外の極値は含まない）。
            「気象庁」は気象庁が10分ごとの観測から求めた日最高・日最低・日最大瞬間風速。両者は一致しないことがあります。
          </p>
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th rowSpan={2}>日付</th>
                  <th colSpan={4}>毎正時から</th>
                  <th colSpan={2}>気象庁</th>
                  <th rowSpan={2}>日最大瞬間風速</th>
                  <th rowSpan={2}>降水量</th>
                </tr>
                <tr>
                  <th>最高</th>
                  <th>最低</th>
                  <th>日較差</th>
                  <th>時間数</th>
                  <th>最高</th>
                  <th>最低</th>
                </tr>
              </thead>
              <tbody>
                {daily.map((d) => (
                  <tr key={d.date}>
                    <td>{d.date.slice(5).replace("-", "/")}</td>
                    <td className="num">{fmtValue(d.hourly_max)}</td>
                    <td className="num">{fmtValue(d.hourly_min)}</td>
                    <td className="num">{fmtValue(d.hourly_range)}</td>
                    <td className={`num ${d.temp_hours < 24 && d.temp_hours > 0 ? "warn" : ""}`}>{d.temp_hours}/24</td>
                    <td className="num">
                      {fmtValue(d.official_max)}
                      {d.official_max_time && <small> {d.official_max_time}</small>}
                    </td>
                    <td className="num">
                      {fmtValue(d.official_min)}
                      {d.official_min_time && <small> {d.official_min_time}</small>}
                    </td>
                    <td className="num">
                      {fmtValue(d.gust)}
                      {d.gust !== null && d.gust_dir !== null && <small> {WIND_DIRS[d.gust_dir]}</small>}
                      {d.gust_time && <small> {d.gust_time}</small>}
                    </td>
                    <td className="num">{d.precip_hours > 0 ? fmtValue(d.precip_sum) : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}
