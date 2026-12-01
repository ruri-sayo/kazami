import { useEffect, useState } from "react";

// ハッシュルーティング（#/station?ids=14296,15041&range=72h）。サーバ側の設定が不要。

export interface Route {
  page: string;
  params: URLSearchParams;
}

function parse(): Route {
  const hash = window.location.hash.replace(/^#\/?/, "");
  const [page, query] = hash.split("?");
  return { page: page || "overview", params: new URLSearchParams(query ?? "") };
}

export function useRoute(): Route {
  const [route, setRoute] = useState(parse);
  useEffect(() => {
    const onChange = () => setRoute(parse());
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return route;
}

export function href(page: string, params: Record<string, string | undefined> = {}): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v) q.set(k, v);
  const s = q.toString();
  return `#/${page}${s ? `?${s}` : ""}`;
}

/** 現在ページの URL パラメータを書き換える（履歴は増やさない） */
export function replaceParams(page: string, params: Record<string, string | undefined>) {
  const url = href(page, params);
  if (window.location.hash !== url) window.history.replaceState(null, "", url);
}
