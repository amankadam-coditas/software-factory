import { useCallback, useEffect, useState } from "react";
import { addProject, cloneProject, listProjects, removeProject, selectProject } from "./api";
import type { ProjectsDto } from "./types";

/** Project list + switching. `epoch` increments on every switch so the event stream reconnects. */
export function useProjects() {
  const [data, setData] = useState<ProjectsDto | null>(null);
  const [epoch, setEpoch] = useState(0);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try { setData(await listProjects()); } catch { /* server unreachable; keep last list */ }
  }, []);
  useEffect(() => { void refresh(); const t = setInterval(refresh, 15000); return () => clearInterval(t); }, [refresh]);

  const guard = useCallback(async (fn: () => Promise<unknown>) => {
    setError("");
    try { await fn(); await refresh(); return true; } catch (e) { setError((e as Error).message); return false; }
  }, [refresh]);

  const select = useCallback(async (id: string) => {
    const ok = await guard(() => selectProject(id));
    if (ok) setEpoch((n) => n + 1);
    return ok;
  }, [guard]);
  const add = useCallback(async (path: string, thenSelect: boolean) => {
    let id = "";
    const ok = await guard(async () => { id = (await addProject(path)).id; });
    if (ok && thenSelect) await select(id);
    return ok;
  }, [guard, select]);
  const clone = useCallback(async (url: string, parent: string, thenSelect: boolean) => {
    let id = "";
    const ok = await guard(async () => { id = (await cloneProject(url, parent)).id; });
    if (ok && thenSelect) await select(id);
    return ok;
  }, [guard, select]);
  const remove = useCallback((id: string) => guard(() => removeProject(id)), [guard]);

  return { data, error, epoch, refresh, select, add, clone, remove, clearError: () => setError("") };
}
export type ProjectsApi = ReturnType<typeof useProjects>;
