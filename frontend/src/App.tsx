import { createContext, useContext, useEffect, useMemo, useState } from "react";
import { api, fmtTime, type Meta, type Station } from "./api";
import { useRoute } from "./router";
import { Overview } from "./pages/Overview";
import { StationPage } from "./pages/Station";
import { Analysis } from "./pages/Analysis";
import { Ranking } from "./pages/Ranking";
import { SystemPage } from "./pages/System";

interface AppData {
  meta: Meta;
  stations: Station[];
  stationById: Map<string, Station>;
}

const DataContext = createContext<AppData | null>(null);

export function useAppData(): AppData {
  const data = useContext(DataContext);
  if (!data) throw new Error("AppData が未読込です");
  return data;
}

const PAGES = [
  { key: "overview", label: "Overview", sub: "全国概況" },
  { key: "station", label: "Station", sub: "地点別" },
  { key: "analysis", label: "Analysis", sub: "解析" },
  { key: "ranking", label: "Ranking", sub: "ランキング" },
  { key: "system", label: "System", sub: "運用状況" },
];

export function App() {
  const route = useRoute();
  const [meta, setMeta] = useState<Meta | null>(null);
  const [stations, setStations] = useState<Station[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    Promise.all([api<Meta>("meta"), api<{ stations: Station[] }>("stations")])
      .then(([m, s]) => {
        setMeta(m);
        setStations(s.stations);
      })
      .catch((e: Error) => setError(e.message));
    // 最新時刻は5分ごとに更新する
    const timer = window.setInterval(() => {
      api<Meta>("meta").then(setMeta).catch(() => undefined);
    }, 5 * 60 * 1000);
    return () => window.clearInterval(timer);
  }, []);

  const data = useMemo<AppData | null>(
    () => (meta && stations ? { meta, stations, stationById: new Map(stations.map((s) => [s.station_id, s])) } : null),
    [meta, stations],
  );

  return (
    <div className="app">
      <header className="topbar">
        <a className="brand" href="#/overview">
          <span className="brand-mark" aria-hidden>
            ⟰
          </span>
          かざみ
        </a>
        <nav>
          {PAGES.map((p) => (
            <a key={p.key} href={`#/${p.key}`} className={route.page === p.key ? "active" : ""}>
              {p.label}
              <small>{p.sub}</small>
            </a>
          ))}
        </nav>
        <span className="latest">最新観測 {fmtTime(meta?.latest_time)}</span>
      </header>
      <main>
        {error && <div className="error">読み込めませんでした: {error}</div>}
        {!data && !error && <div className="loading">読み込み中…</div>}
        {data && (
          <DataContext.Provider value={data}>
            {route.page === "overview" && <Overview params={route.params} />}
            {route.page === "station" && <StationPage params={route.params} />}
            {route.page === "analysis" && <Analysis params={route.params} />}
            {route.page === "ranking" && <Ranking params={route.params} />}
            {route.page === "system" && <SystemPage />}
          </DataContext.Provider>
        )}
      </main>
      <footer className="footer">
        {meta && (
          <>
            <p>出典: {meta.attribution.data}。{meta.attribution.map}。</p>
            <p>{meta.attribution.processing}</p>
          </>
        )}
      </footer>
    </div>
  );
}
