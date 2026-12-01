import { useEffect, useState } from "react";
import { api, fmtTime, fmtValue, fromInputValue, toInputValue, type RankingResult } from "../api";
import { useAppData } from "../App";
import { href, replaceParams } from "../router";

const DAILY_KINDS = new Set(["gust_max", "daily_range"]);

function RankingCard({ kind, time, date, limit }: { kind: string; time: string | null; date: string | null; limit: number }) {
  const [data, setData] = useState<RankingResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const daily = DAILY_KINDS.has(kind);

  useEffect(() => {
    api<RankingResult>("ranking", { kind, limit, time: daily ? undefined : time, date: daily ? date : undefined })
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch((e: Error) => setError(e.message));
  }, [kind, time, date, limit, daily]);

  return (
    <section className="card ranking">
      <h2>{data?.label ?? kind}</h2>
      {error && <div className="error">{error}</div>}
      {data && (
        <>
          <p className="note">
            {daily ? `${data.date ?? "—"}（気象庁の日別値）` : fmtTime(data.time)}
            {data.compare_time && `／比較 ${fmtTime(data.compare_time)}`}・有効 {data.valid_count} 地点
          </p>
          {data.rows.length === 0 ? (
            <p className="empty">{daily && !data.date ? "日別値はまだ取得されていません。" : "該当する地点がありません。"}</p>
          ) : (
            <ol className="rank-list">
              {data.rows.map((r) => (
                <li key={r.station_id}>
                  <span className="rank">{r.rank}</span>
                  <a href={href("station", { ids: r.station_id })}>
                    {r.name}
                    <small>{r.area ?? r.pref}</small>
                  </a>
                  <span className="num">
                    {fmtValue(r.value, data.unit === "cm" ? 0 : 1)}
                    <small> {data.unit}</small>
                  </span>
                </li>
              ))}
            </ol>
          )}
          {data.note && <p className="note">{data.note}</p>}
        </>
      )}
    </section>
  );
}

export function Ranking({ params }: { params: URLSearchParams }) {
  const { meta } = useAppData();
  const [time, setTime] = useState<string | null>(params.get("t"));
  const [date, setDate] = useState<string | null>(params.get("date"));
  const [limit, setLimit] = useState(Number(params.get("n")) || 10);
  const shown = time ?? meta.latest_time;

  useEffect(() => {
    replaceParams("ranking", { t: time ?? undefined, date: date ?? undefined, n: limit !== 10 ? String(limit) : undefined });
  }, [time, date, limit]);

  return (
    <div className="page">
      <h1>ランキング</h1>
      <div className="toolbar">
        <label>
          時刻
          <input
            type="datetime-local"
            step={3600}
            value={shown ? toInputValue(shown) : ""}
            min={meta.earliest_time ? toInputValue(meta.earliest_time) : undefined}
            max={meta.latest_time ? toInputValue(meta.latest_time) : undefined}
            onChange={(e) => setTime(e.target.value ? fromInputValue(e.target.value) : null)}
          />
        </label>
        <button onClick={() => setTime(null)}>最新</button>
        <label>
          日別値の日付
          <input
            type="date"
            value={date ?? meta.daily_range[1] ?? ""}
            min={meta.daily_range[0] ?? undefined}
            max={meta.daily_range[1] ?? undefined}
            onChange={(e) => setDate(e.target.value || null)}
          />
        </label>
        <label>
          件数
          <select value={limit} onChange={(e) => setLimit(Number(e.target.value))}>
            {[10, 20, 50].map((n) => (
              <option key={n} value={n}>
                上位 {n}
              </option>
            ))}
          </select>
        </label>
      </div>
      <p className="hint">
        毎正時の値（品質フラグが正常のもの）で順位付け。24時間の増減は同じ地点の24時間前の正時値との差で、どちらかが無い地点は除外します。
        「有効」は比較できた地点数。日最大瞬間風速・日較差は気象庁の日別値（日界1〜24時）。
      </p>
      <div className="ranking-grid">
        {meta.rankings.map((r) => (
          <RankingCard key={r.kind} kind={r.kind} time={time} date={date} limit={limit} />
        ))}
      </div>
    </div>
  );
}
