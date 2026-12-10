import { useEffect, useRef, useState } from "react";

/** Fetch once, then again whenever `key` changes (debounced, so a burst of LLM calls is one
 *  refetch). The last good data stays on screen while a refetch is in flight or fails. */
export function useFetched<T>(fetcher: () => Promise<T>, key: string, enabled = true) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);
  const fn = useRef(fetcher);
  fn.current = fetcher;
  const has = useRef(false);
  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    const t = setTimeout(async () => {
      try {
        const d = await fn.current();
        if (alive) { has.current = true; setData(d); setError(null); }
      } catch (e) {
        if (alive) setError(e instanceof Error ? e.message : String(e));
      }
    }, has.current ? 800 : 0);
    return () => { alive = false; clearTimeout(t); };
  }, [key, nonce, enabled]);
  return { data, error, loading: data == null && error == null, retry: () => setNonce((n) => n + 1) };
}
