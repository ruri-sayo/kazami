import { useEffect, useState } from "react";
import { api, fmtTime } from "../api";
import { useAppData } from "../App";

interface ElementStat {
  observing_stations: number;
  missing: number;
  missing_rate: number | null;
}
interface SystemData {
  status: {
    now: string;
    schema_version: number;
    db_size_bytes: number;
    stations: { total: number; active: number };
    observations: { count: number; first: string | null; last: string | null; by_source: Record<string, number> };
    last_successful_fetch_at: string | null;
    success_rate_window: { hours: number; since: string; successful_hours: number; rate: number };
    latest_snapshot: { observed_at?: string; stations_reported?: number; elements?: Record<string, ElementStat> };
    notifications: { group_id: string; enabled: number; in_config: number; last_sent: string | null; last_status: string | null; failed_in_window: number }[];
    backups: { name: string; bytes: number }[];
    backup_count: number;
    notify_send: boolean;
  };
  ingestion_logs: {
    id: number;
    kind: string;
    target_time: string;
    status: string;
    finished_at: string | null;
    http_status: number | null;
    attempts: number;
    station_count: number | null;
    inserted: number | null;
    updated: number | null;
    unchanged: number | null;
    message: string | null;
  }[];
  notification_logs: { id: number; group_id: string; kind: string; target_time: string; status: string; attempts: number; http_status: number | null; created_at: string; error: string | null }[];
  daily_logs: { target_time: string; status: string; finished_at: string | null; message: string | null }[];
}

const COLUMN_LABELS: Record<string, string> = {
  temp: "気温",
  humidity: "湿度",
  precip_1h: "降水量1h",
  precip_3h: "降水量3h",
  precip_24h: "降水量24h",
  wind_speed: "風速",
  wind_dir: "風向",
  sun_1h: "日照1h",
  snow_depth: "積雪深",
  snowfall_1h: "降雪量1h",
  snowfall_6h: "降雪量6h",
  snowfall_12h: "降雪量12h",
  snowfall_24h: "降雪量24h",
  pressure: "現地気圧",
  sea_level_pressure: "海面気圧",
};

const fmtBytes = (n: number) => (n > 1e9 ? `${(n / 1e9).toFixed(2)} GB` : `${(n / 1e6).toFixed(1)} MB`);
const time = (iso: string | null | undefined) => (iso && iso.length > 10 ? fmtTime(iso, true) : (iso ?? "—"));

export function SystemPage() {
  const { meta } = useAppData();
  const [data, setData] = useState<SystemData | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const load = () =>
      api<SystemData>("system")
        .then((d) => {
          setData(d);
          setError(null);
        })
        .catch((e: Error) => setError(e.message));
    load();
    const timer = window.setInterval(load, 60 * 1000);
    return () => window.clearInterval(timer);
  }, []);

  if (error) return <div className="page"><div className="error">{error}</div></div>;
  if (!data) return <div className="page loading">読み込み中…</div>;
  const s = data.status;
  const ageHours = meta.latest_time ? (Date.now() - new Date(meta.latest_time).getTime()) / 3600000 : null;
  const healthy = ageHours !== null && ageHours < 2;

  return (
    <div className="page">
      <h1>運用状況</h1>
      <div className="kpis">
        <div className={`kpi ${healthy ? "ok" : "bad"}`}>
          <span>最新観測</span>
          <strong>{fmtTime(meta.latest_time)}</strong>
          <small>{ageHours !== null ? `${ageHours.toFixed(1)} 時間前` : "データなし"}</small>
        </div>
        <div className={`kpi ${s.success_rate_window.rate >= 0.95 ? "ok" : "bad"}`}>
          <span>取得成功率（直近{s.success_rate_window.hours}時間）</span>
          <strong>{(s.success_rate_window.rate * 100).toFixed(0)}%</strong>
          <small>{s.success_rate_window.successful_hours}/{s.success_rate_window.hours} 時刻</small>
        </div>
        <div className="kpi">
          <span>観測所</span>
          <strong>{s.stations.active}</strong>
          <small>稼働中（登録 {s.stations.total}）</small>
        </div>
        <div className="kpi">
          <span>観測レコード</span>
          <strong>{s.observations.count.toLocaleString()}</strong>
          <small>{time(s.observations.first)} 〜</small>
        </div>
        <div className="kpi">
          <span>DB</span>
          <strong>{fmtBytes(s.db_size_bytes)}</strong>
          <small>スキーマ v{s.schema_version}</small>
        </div>
        <div className="kpi">
          <span>バックアップ</span>
          <strong>{s.backup_count}</strong>
          <small>{s.backups.at(-1)?.name ?? "なし"}</small>
        </div>
      </div>

      <div className="grid-2">
        <section className="card">
          <h2>最新時刻の欠測状況</h2>
          <p className="note">
            {time(s.latest_snapshot.observed_at)}・報告 {s.latest_snapshot.stations_reported ?? 0} 地点。
            「観測地点」はその要素を観測している地点、「欠測」は観測しているが値がない地点。
          </p>
          <table className="table">
            <thead>
              <tr>
                <th>要素</th>
                <th>観測地点</th>
                <th>欠測</th>
                <th>欠測率</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(s.latest_snapshot.elements ?? {}).map(([k, v]) => (
                <tr key={k}>
                  <td>{COLUMN_LABELS[k] ?? k}</td>
                  <td className="num">{v.observing_stations}</td>
                  <td className="num">{v.missing}</td>
                  <td className={`num ${v.missing_rate !== null && v.missing_rate > 0.05 ? "warn" : ""}`}>
                    {v.missing_rate === null ? "—" : `${(v.missing_rate * 100).toFixed(1)}%`}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>

        <section className="card">
          <h2>Discord 通知</h2>
          <p className="note">送信モード: {s.notify_send ? "送信" : "dry-run（送信しない）"}</p>
          <table className="table">
            <thead>
              <tr>
                <th>グループ</th>
                <th>有効</th>
                <th>最終送信</th>
                <th>直近状態</th>
                <th>失敗(24h)</th>
              </tr>
            </thead>
            <tbody>
              {s.notifications.map((n) => (
                <tr key={n.group_id}>
                  <td>{n.group_id}</td>
                  <td>{n.enabled && n.in_config ? "○" : "—"}</td>
                  <td>{time(n.last_sent)}</td>
                  <td className={n.last_status === "failed" ? "warn" : ""}>{n.last_status ?? "—"}</td>
                  <td className={`num ${n.failed_in_window > 0 ? "warn" : ""}`}>{n.failed_in_window}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <h3>日別値の取得</h3>
          <table className="table">
            <tbody>
              {data.daily_logs.length === 0 && (
                <tr>
                  <td>まだ実行されていません</td>
                </tr>
              )}
              {data.daily_logs.map((d, i) => (
                <tr key={i}>
                  <td>{d.target_time.slice(0, 10)}</td>
                  <td className={d.status === "success" ? "" : "warn"}>{d.status}</td>
                  <td>{d.message}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      </div>

      <section className="card">
        <h2>取得ログ（直近）</h2>
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th>対象時刻</th>
                <th>種別</th>
                <th>状態</th>
                <th>HTTP</th>
                <th>試行</th>
                <th>地点</th>
                <th>追加</th>
                <th>更新</th>
                <th>完了</th>
                <th>メッセージ</th>
              </tr>
            </thead>
            <tbody>
              {data.ingestion_logs.map((l) => (
                <tr key={l.id}>
                  <td>{time(l.target_time)}</td>
                  <td>{l.kind}</td>
                  <td className={l.status === "success" ? "" : "warn"}>{l.status}</td>
                  <td className="num">{l.http_status ?? "—"}</td>
                  <td className="num">{l.attempts}</td>
                  <td className="num">{l.station_count ?? "—"}</td>
                  <td className="num">{l.inserted ?? "—"}</td>
                  <td className="num">{l.updated ?? "—"}</td>
                  <td>{time(l.finished_at)}</td>
                  <td className="msg">{l.message}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card">
        <h2>通知ログ（直近）</h2>
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th>対象時刻</th>
                <th>グループ</th>
                <th>種別</th>
                <th>状態</th>
                <th>試行</th>
                <th>HTTP</th>
                <th>記録</th>
                <th>エラー</th>
              </tr>
            </thead>
            <tbody>
              {data.notification_logs.map((l) => (
                <tr key={l.id}>
                  <td>{time(l.target_time)}</td>
                  <td>{l.group_id}</td>
                  <td>{l.kind}</td>
                  <td className={l.status === "failed" ? "warn" : ""}>{l.status}</td>
                  <td className="num">{l.attempts}</td>
                  <td className="num">{l.http_status ?? "—"}</td>
                  <td>{time(l.created_at)}</td>
                  <td className="msg">{l.error}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      <p className="hint">API: /api/health（最新観測が3時間以内なら 200）、/api/docs。バージョン {meta.version}。</p>
    </div>
  );
}
