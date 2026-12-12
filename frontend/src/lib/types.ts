export type Task = {
  id: string; title: string; origin?: string; status: string; retries: number;
  commit_sha?: string | null; pushed?: boolean;
  description?: string; kind?: "feature" | "dependency" | "test"; depends_on?: string[];
  target_files?: string[]; contract_tokens?: string[]; acceptance_ref?: string[];
  standards_rules?: string[]; test_targets?: string[]; model?: string | null;
  base_sha?: string | null; replanned?: boolean; notes?: string[];
};
export type TaskUsage = { task_id: string; turns: number; prompt_tokens: number; completion_tokens: number; total_tokens: number; cost_usd: number };
export type TaskDetailDto = {
  task: Task; usage: TaskUsage; diff: string; diff_kind: "commit" | "working" | null;
  events: { ts: string; type: string; data: Record<string, any> }[];
};
export type ChangeRequest = {
  id: string; text: string; channel?: "http" | "inbox" | "poller" | "github"; operator_relayed?: boolean;
  received_at?: string; absorbed_at?: string | null; failed?: boolean; absorbed?: boolean; planned?: boolean;
  task_ids?: string[]; cancelled_task_ids?: string[]; error?: string | null;
};
export type Escalation = { id: string; question: string; proposed_default: string; raised_at?: string; timeout_s?: number };
export type Telemetry = { configured?: boolean; last_sent_at?: string | null; last_status?: number | null };
export type Harness = {
  name: string; version?: string | null; version_source?: "detected" | "pinned" | null;
  custom_bin?: boolean; model?: string | null; fast_model?: string | null; fallbacks?: number;
};
export type RunStateDto = {
  harness?: Harness;
  stage?: string; running?: boolean; resumable?: boolean; stoppable?: boolean; dark_mode?: boolean;
  defaults?: { dark?: boolean };
  error?: string | null; repo?: string | null; repo_bound?: boolean;
  run_id?: string; feature?: string; started_at?: string; current_task_id?: string | null; finished?: boolean;
  deadline?: { phase?: string; seconds_to_freeze?: number | null };
  human_interventions?: number;
  telemetry?: Telemetry;
  /** The status block the factory reports (event status protocol), as plain text. */
  status_text?: string | null;
  tasks?: Task[];
  tests_baseline_passed?: number; tests_current_passed?: number; tests_current_failed?: number;
  tests_regressions?: number; qa_tests_added?: number;
  /** Newest test_run event: null until any suite has run. */
  tests_last_run?: { ts?: string; stage?: string; task?: string; passed?: boolean; n_passed?: number; n_failed?: number; reasons?: string[] } | null;
  /** The current run's usage (what the budget counts); project_* cover every run of the project. */
  ledger?: { total_tokens?: number; cost_usd?: number; calls?: number; failovers?: number; project_cost_usd?: number; project_calls?: number };
  budget?: { max_usd?: number; reserve_usd?: number };
  change_requests?: ChangeRequest[];
  escalations?: Escalation[];
  escalation_timeout_s?: number;
};

export type Tone = "neutral" | "ok" | "warn" | "bad" | "info";
export type Project = {
  id: string; name: string; path: string; exists: boolean; remote: string; branch: string;
  last_stage: string | null; active: boolean;
};
export type ProjectsDto = { active: string | null; running: boolean; projects: Project[] };
export type PreflightCheck = { name: string; ok: boolean; detail: string };
export type PreflightDto = { repo: string; ok: boolean; checks: PreflightCheck[] };
export type Validation = { valid: boolean; reason: string; path: string };
export type PickResult = { cancelled: boolean; path: string | null; validation: Validation | null };

// Run history and model spend (/api/history, /api/usage), rebuilt from the project's
// append-only events.jsonl and ledger.jsonl.
export type ModelSpend = {
  model: string; calls: number; prompt_tokens: number; completion_tokens: number; cached_tokens: number;
  cost_usd: number; errors: number; avg_latency_ms: number; estimated_calls: number;
  landed_after_failover: number; stages: Record<string, number>;
};
export type FailoverRoute = { from: string; to: string; count: number; statuses: Record<string, number>; last_at: string | null };
export type RunOutcome = "running" | "finished" | "done" | "failed" | "frozen" | "stopped" | "budget" | "interrupted";
export type RunSummary = {
  run_id: string; feature: string | null; started_at: string; ended_at: string; stage: string | null;
  outcome: RunOutcome; error: string | null; current: boolean;
  tasks_total: number; tasks_done: number; tasks_failed: number; tasks_skipped: number;
  commits: number; last_pushed_sha: string | null; resumes: number; stops: number;
  escalations: number; change_requests: number;
  calls: number; prompt_tokens: number; completion_tokens: number; cost_usd: number;
  failovers: number; llm_errors: number; models: ModelSpend[]; failover_routes: FailoverRoute[];
};
export type HistoryDto = { runs: RunSummary[]; total_cost_usd: number };
export type UsageDto = { run_id: string | null; models: ModelSpend[]; failover_routes: FailoverRoute[]; calls: number; cost_usd: number; failovers: number };
