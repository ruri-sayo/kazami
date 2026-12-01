// 色尺度。地図の色は要素ごとに固定範囲（domain）で塗り、アニメーション中も変えない。

export type Stop = [number, string];

const PALETTES: Record<string, string[]> = {
  // 寒色→暖色（気温）
  temp: ["#3b1f7a", "#2f5fb3", "#3e9bd1", "#8fd0e6", "#e8f2d0", "#f6d36b", "#f29a3a", "#d9482b", "#8f1d21"],
  snow: ["#f1f5fb", "#c6dbef", "#8fbde0", "#4f97cf", "#2166ac", "#5b3a9a", "#2d004b"],
  precip: ["#e8f4fb", "#9fd3ef", "#3a9bd9", "#1f5fbf", "#f2c94c", "#ef8a2e", "#d7301f", "#8b0057"],
  wind: ["#f0f6f0", "#bfe3c2", "#7cc38a", "#e7d25b", "#f08b37", "#d63b2b", "#7b1d5b"],
  humidity: ["#f7e6c4", "#e8d6a0", "#b6d7a8", "#6fbf9b", "#3a9fb1", "#2c6ea8", "#253f86"],
  sun: ["#4b4f63", "#7d7f8c", "#b9a86b", "#f0c94d", "#ffe680"],
  pressure: ["#5e3c99", "#3f6fb6", "#8ec3de", "#f4f4f4", "#f5b971", "#d65f3a", "#8c1c13"],
  // 発散型（差分）: 負=青、0=白、正=赤
  diverging: ["#08306b", "#2f6db1", "#7fb2d9", "#d6e6f2", "#f7f7f7", "#f7d4c4", "#e6886c", "#c0392b", "#67000d"],
  gust: ["#f0f6f0", "#bfe3c2", "#e7d25b", "#f08b37", "#d63b2b", "#7b1d5b", "#2d0030"],
};

export function stops(palette: string, domain: [number, number]): Stop[] {
  const colors = PALETTES[palette] ?? PALETTES.temp;
  const [lo, hi] = domain;
  return colors.map((c, i) => [lo + ((hi - lo) * i) / (colors.length - 1), c]);
}

function hexToRgb(hex: string): [number, number, number] {
  const n = parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

export function colorAt(value: number, s: Stop[]): string {
  if (value <= s[0][0]) return s[0][1];
  if (value >= s[s.length - 1][0]) return s[s.length - 1][1];
  for (let i = 1; i < s.length; i++) {
    if (value <= s[i][0]) {
      const [v0, c0] = s[i - 1];
      const [v1, c1] = s[i];
      const t = (value - v0) / (v1 - v0);
      const a = hexToRgb(c0);
      const b = hexToRgb(c1);
      const m = a.map((x, k) => Math.round(x + (b[k] - x) * t));
      return `rgb(${m[0]},${m[1]},${m[2]})`;
    }
  }
  return s[s.length - 1][1];
}

/** MapLibre の interpolate 式 */
export function colorExpression(s: Stop[]): unknown[] {
  return ["interpolate", ["linear"], ["get", "v"], ...s.flatMap(([v, c]) => [v, c])];
}

export function gradientCss(s: Stop[]): string {
  const lo = s[0][0];
  const hi = s[s.length - 1][0];
  return `linear-gradient(to right, ${s.map(([v, c]) => `${c} ${((v - lo) / (hi - lo)) * 100}%`).join(", ")})`;
}

// 系列色（複数地点比較）: 区別しやすい順
export const SERIES_COLORS = ["#2f6db1", "#d9482b", "#2e9e5b", "#8e44ad", "#e08e0b", "#17a2b8", "#c2185b", "#5d6d7e", "#7cb342", "#6d4c41"];
