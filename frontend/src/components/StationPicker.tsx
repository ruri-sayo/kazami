import { useMemo, useState } from "react";
import type { Station } from "../api";
import { SERIES_COLORS } from "../colors";

export const HOKKAIDO_11 = ["11016", "15041", "12442", "14163", "16217", "14296", "21312", "23232", "17341", "20432", "19432"];

export function StationPicker({
  stations,
  selected,
  onChange,
  max = 10,
}: {
  stations: Station[];
  selected: string[];
  onChange: (ids: string[]) => void;
  max?: number;
}) {
  const [query, setQuery] = useState("");
  const byId = useMemo(() => new Map(stations.map((s) => [s.station_id, s])), [stations]);
  const matches = useMemo(() => {
    const q = query.trim();
    if (!q) return [];
    return stations
      .filter((s) => s.active && !selected.includes(s.station_id))
      .filter(
        (s) =>
          s.name_ja.includes(q) ||
          (s.name_kana ?? "").includes(q) ||
          (s.name_en ?? "").toLowerCase().includes(q.toLowerCase()) ||
          s.station_id.startsWith(q) ||
          (s.pref_name ?? "").includes(q),
      )
      .slice(0, 12);
  }, [query, stations, selected]);

  return (
    <div className="picker">
      <div className="chips">
        {selected.map((id, i) => (
          <span className="chip" key={id} style={{ borderColor: SERIES_COLORS[i % SERIES_COLORS.length] }}>
            <span className="dot" style={{ background: SERIES_COLORS[i % SERIES_COLORS.length] }} />
            {byId.get(id)?.name_ja ?? id}
            <button aria-label={`${byId.get(id)?.name_ja ?? id} を外す`} onClick={() => onChange(selected.filter((x) => x !== id))}>
              ×
            </button>
          </span>
        ))}
      </div>
      <div className="picker-search">
        <input
          type="search"
          placeholder={selected.length >= max ? `最大 ${max} 地点` : "地点を追加（名称・ID・都道府県）"}
          value={query}
          disabled={selected.length >= max}
          onChange={(e) => setQuery(e.target.value)}
        />
        {matches.length > 0 && (
          <ul className="picker-list">
            {matches.map((s) => (
              <li key={s.station_id}>
                <button
                  onClick={() => {
                    onChange([...selected, s.station_id]);
                    setQuery("");
                  }}
                >
                  {s.name_ja}
                  <small>
                    {s.station_id}・{s.area_name}
                  </small>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
