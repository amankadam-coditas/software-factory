import { useCallback, useEffect, useState } from "react";

/**
 * The control room's place lives in the URL hash, so a refresh, a bookmark or a shared link
 * comes back to it: #/<view>[/<sub>][?task=<id>]. Back and forward move between places.
 */
export type Route = { view: string; sub?: string; task?: string };

export function parseHash(hash: string): Route {
  const [path, query = ""] = hash.replace(/^#\/?/, "").split("?");
  const [view = "", sub] = path.split("/").map((p) => { try { return decodeURIComponent(p); } catch { return p; } });
  const task = new URLSearchParams(query).get("task") || undefined;
  return { view, sub: sub || undefined, task };
}

export function formatHash(r: Route): string {
  let h = "#/" + encodeURIComponent(r.view) + (r.sub ? "/" + encodeURIComponent(r.sub) : "");
  if (r.task) h += "?task=" + encodeURIComponent(r.task);
  return h;
}

export function useRoute<V extends string>(views: readonly V[], fallback: V) {
  const read = useCallback((): Route & { view: V } => {
    const r = parseHash(window.location.hash);
    return { ...r, view: (views as readonly string[]).includes(r.view) ? (r.view as V) : fallback };
  }, [views, fallback]);
  const [route, setRoute] = useState(read);
  useEffect(() => {
    const on = () => setRoute(read());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, [read]);
  const go = useCallback((next: Partial<Route>, replace = false) => {
    const cur = parseHash(window.location.hash);
    const merged: Route = { view: cur.view || fallback, sub: cur.sub, task: cur.task, ...next };
    if (next.view && next.view !== cur.view && !("sub" in next)) merged.sub = undefined;   // a new view starts fresh
    const h = formatHash(merged);
    if (h === window.location.hash) return;
    if (replace) { history.replaceState(null, "", h); setRoute(read()); }
    else window.location.hash = h;                                                      // fires hashchange
  }, [fallback, read]);
  return { route, go };
}
