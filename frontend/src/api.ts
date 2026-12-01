// API クライアントと型。サーバ側の定義は backend/src/kazami/api/。

export type Status = "o" | "q" | "m" | "n" | "-";

export interface ElementDef {
  key: string;
  label: string;
  unit: string;
  column: string;
  domain: [number, number];
  palette: string;
  decimals: number;
  scale: number;
  diff_hours: number | null;
  note: string;
}

export interface Meta {
  version: string;
  now: string;
  latest_time: string | null;
  earliest_time: string | null;
  earliest_any: string | null;
  daily_range: [string | null, string | null];
  elements: ElementDef[];
  rankings: { kind: string; label: string }[];
  attribution: { data: string; processing: string; map: string };
}

export interface Station {
  station_id: string;
  name_ja: string;
  name_kana: string | null;
  name_en: string | null;
  station_type: string | null;
  pref_name: string | null;
  area_name: string | null;
  region_name: string | null;
  lat: number;
  lon: number;
  alt_m: number | null;
  has_temp: number;
  has_precip: number;
  has_wind: number;
  has_sun: number;
  has_snow: number;
  has_humidity: number;
  has_pressure: number;
  active: number;
}

export interface Frames {
  element: string;
  station_ids: string[];
  times: string[];
  values: (number | null)[][];
  status: string[];
}

export interface DailyMap {
  field: string;
  label: string;
  unit: string;
  domain: [number, number];
  date: string | null;
  station_ids: string[];
  values: (number | null)[];
  status: string;
  extra: ({ time: string | null; dir: number | null } | null)[];
}

export interface Timeseries {
  element: string;
  times: string[];
  series: { station_id: string; values: (number | null)[]; status: string }[];
}

export interface DailyRow {
  date: string;
  hourly_max: number | null;
  hourly_min: number | null;
  hourly_mean: number | null;
  hourly_range: number | null;
  temp_hours: number;
  precip_sum: number | null;
  precip_hours: number;
  official_max: number | null;
  official_max_time: string | null;
  official_min: number | null;
  official_min_time: string | null;
  gust: number | null;
  gust_dir: number | null;
  gust_time: string | null;
}

export interface RankingResult {
  kind: string;
  label: string;
  unit: string;
  time: string | null;
  date: string | null;
  compare_time?: string | null;
  note?: string;
  valid_count: number;
  rows: { rank: number; station_id: string; value: number; name: string; pref: string | null; area: string | null }[];
}

export interface Heatmap {
  mode: string;
  element: string;
  times: string[];
  rows: string[];
  row_ids: string[] | null;
  values: (number | null)[][];
  counts: number[][] | null;
  method: string;
}

export class ApiError extends Error {}

export async function api<T>(path: string, params: Record<string, string | number | undefined | null> = {}): Promise<T> {
  const query = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") query.set(k, String(v));
  }
  const url = `/api/${path}${query.toString() ? `?${query}` : ""}`;
  const res = await fetch(url);
  if (!res.ok) {
    let detail = `${res.status}`;
    try {
      const body = await res.json();
      detail = body.detail ?? detail;
    } catch {
      /* 本文なし */
    }
    throw new ApiError(detail);
  }
  return (await res.json()) as T;
}

// ---------------------------------------------------------------- 時刻（すべてJST）

const pad = (n: number) => String(n).padStart(2, "0");

/** ISO（+09:00）→ JST の各要素。ブラウザのタイムゾーンに依存しない。 */
export function jstParts(iso: string) {
  const d = new Date(new Date(iso).getTime() + 9 * 3600 * 1000);
  return { y: d.getUTCFullYear(), m: d.getUTCMonth() + 1, d: d.getUTCDate(), h: d.getUTCHours(), min: d.getUTCMinutes() };
}

export function fmtTime(iso: string | null | undefined, withYear = false): string {
  if (!iso) return "—";
  const p = jstParts(iso);
  const date = `${withYear ? `${p.y}/` : ""}${pad(p.m)}/${pad(p.d)}`;
  return `${date} ${pad(p.h)}:${pad(p.min)}`;
}

export function toInputValue(iso: string): string {
  const p = jstParts(iso);
  return `${p.y}-${pad(p.m)}-${pad(p.d)}T${pad(p.h)}:00`;
}

export function fromInputValue(value: string): string {
  // "YYYY-MM-DDTHH:MM" を JST として解釈
  return `${value.slice(0, 13)}:00:00+09:00`;
}

export function addHours(iso: string, hours: number): string {
  const t = new Date(iso).getTime() + hours * 3600 * 1000;
  const p = jstParts(new Date(t).toISOString());
  return `${p.y}-${pad(p.m)}-${pad(p.d)}T${pad(p.h)}:${pad(p.min)}:00+09:00`;
}

export function fmtValue(v: number | null | undefined, decimals = 1): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return v.toFixed(decimals);
}

export const WIND_DIRS = ["静穏", "北北東", "北東", "東北東", "東", "東南東", "南東", "南南東", "南", "南南西", "南西", "西南西", "西", "西北西", "北西", "北北西", "北"];
