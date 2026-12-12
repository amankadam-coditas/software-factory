// The only routes the server offers: /api/state, /api/events, /api/run, /api/run/stop,
// /api/run/resume, /api/change-request, /api/escalations/:id/answer, /api/artifacts/:name,
// /api/diff, /api/tasks/:id, /api/history, /api/usage, /api/extract-text.
export async function api(path: string, opts?: RequestInit): Promise<Response> {
  const r = await fetch(path, opts);
  if (!r.ok) {
    let detail = r.statusText;
    try { detail = (await r.json()).detail || detail; } catch { /* not json */ }
    throw new Error(detail);
  }
  return r;
}
const post = (path: string, body: unknown) =>
  api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

export const startRun = (feature: string, repo: string | null, dark?: boolean) =>
  post("/api/run", { feature, repo, ...(dark == null ? {} : { dark }) });
export const stopRun = () => post("/api/run/stop", {});
export const resumeRun = () => post("/api/run/resume", {});
export const sendChangeRequest = (text: string) => post("/api/change-request", { text, operator_relayed: true });
export const answerEscalation = (id: string, response: string) =>
  post(`/api/escalations/${encodeURIComponent(id)}/answer`, { response });
export const fetchArtifact = async (name: string) =>
  (await api(name === "@diff" ? "/api/diff" : "/api/artifacts/" + name)).text();

// Projects: the repos the control room can switch between (run state stays in each repo's .factory/).
import type { PreflightDto, ProjectsDto } from "./types";
export const listProjects = async (): Promise<ProjectsDto> => (await api("/api/projects")).json();
export const addProject = async (path: string) => (await post("/api/projects", { path })).json();
export const removeProject = (id: string) => api(`/api/projects/${id}`, { method: "DELETE" });
export const selectProject = (id: string) => post(`/api/projects/${id}/select`, {});
export const runPreflight = async (projectId?: string): Promise<PreflightDto> =>
  (await post("/api/preflight", { project_id: projectId ?? null })).json();
import type { PickResult, Validation } from "./types";
/** Opens the operating system's own folder dialog (on the machine running the server). */
export const pickFolder = async (kind: "repo" | "folder"): Promise<PickResult> =>
  (await post("/api/fs/pick", { kind })).json();
export const validateProject = async (path: string): Promise<Validation> =>
  (await post("/api/projects/validate", { path })).json();
export const cloneProject = async (url: string, parent?: string): Promise<{ id: string; path: string; cloned: boolean }> =>
  (await post("/api/projects/clone", { url, parent: parent || null })).json();
import type { TaskDetailDto } from "./types";
/** One task with usage, its full event history and its diff. 404 on servers older than this route. */
export const fetchTask = async (id: string): Promise<TaskDetailDto> =>
  (await api(`/api/tasks/${encodeURIComponent(id)}`)).json();
import type { HistoryDto, UsageDto } from "./types";
/** Every run of the active project, newest first. */
export const fetchHistory = async (): Promise<HistoryDto> => (await api("/api/history")).json();
/** Spend per model and failover routes for one run ("current" or a run id), or all runs. */
export const fetchUsage = async (run?: string): Promise<UsageDto> =>
  (await api("/api/usage" + (run ? `?run=${encodeURIComponent(run)}` : ""))).json();
