import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 開発時は API（kazami serve, 127.0.0.1:8090）へプロキシする
export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: { "/api": "http://127.0.0.1:8090" },
  },
  build: {
    outDir: "dist",
    // 地図（MapLibre）とグラフ（ECharts）で約2MB（gzip 約600KB）。tailnet 内の利用なので分割しない
    chunkSizeWarningLimit: 2500,
  },
});
