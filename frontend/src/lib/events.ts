import type { Tone } from "./types";

/** Every event type the server emits. EventSource only delivers named events we listen for,
 *  so a type missing here is silently dropped: keep in step with the backend's emit calls. */
export const EVENT_TYPES = [
  // run lifecycle
  "run_started", "run_resumed", "run_stopped", "run_finished", "run_frozen", "stage_changed", "phase_changed",
  "lockdown_started", "deadline_stop", "git_setup", "git_lock_cleared", "scout",
  "plan_ready", "plan_rejected", "plan_auto_resolved", "ui_kit_rules", "trail_committed", "github_issue", "github_issues_baseline", "browser_check", "delta_plan_ready", "replan_failed",
  // tasks and git
  "task_status", "task_failed_check", "task_interrupted", "rollback", "test_run",
  "commit", "push", "reset", "report_published", "qa_started", "qa_test_dropped", "qa_fix_round", "qa_known_gaps", "tests_required", "qa_report", "gate_fix", "gate_report",
  // change requests and humans
  "cr_received", "cr_duplicate", "cr_planning", "cr_absorbed", "cr_waiting", "cr_deferred", "cr_failed",
  "escalation_requested", "escalation_resolved", "human_input",
  // agents, models, spend
  "agent_started", "agent_event", "agent_finished", "llm_call", "failover", "budget_exhausted",
  "telemetry_sent", "error",
] as const;

/** Events that only add detail; they never change run state, so they don't trigger a reload. */
export const CHATTY = new Set(["llm_call", "agent_event", "telemetry_sent", "scout", "agent_started"]);

export type RawEvent = { ts: string; type: string; data: Record<string, any> };
export type Category = "milestone" | "agent" | "llm";
export type FactoryEvent = RawEvent & {
  id: number; category: Category; tone: Tone; task?: string;
  title: string; detail?: string;
};

const short = (sha?: string | null) => (sha ? String(sha).slice(0, 7) : "?");
const human = (s?: string) => { const t = String(s ?? "").replace(/_/g, " ").toLowerCase(); return t.charAt(0).toUpperCase() + t.slice(1); };
const ktok = (n?: number) => (n == null ? "?" : n >= 1000 ? (n / 1000).toFixed(1) + "k" : String(n));
const secs = (ms?: number) => (ms == null ? "" : ms >= 1000 ? (ms / 1000).toFixed(1) + "s" : ms + "ms");
const firstLine = (s: unknown, max = 160) => {
  const t = String(s ?? "").trim().split("\n")[0];
  return t.length > max ? t.slice(0, max - 1) + "…" : t;
};
const plural = (n: number, w: string) => `${n} ${w}${n === 1 ? "" : "s"}`;

/** Long Windows temp paths and repo-absolute paths shortened to what an operator recognises. */
export function shortPath(p: string): string {
  const s = p.replace(/\\\\/g, "\\");
  const parts = s.split(/[\\/]/).filter(Boolean);
  return parts.length > 3 && /^[A-Za-z]:$|^Users$|^home$|^tmp$/i.test(parts[0]) ? "…/" + parts.slice(-2).join("/") : s;
}

function agentEvent(d: Record<string, any>): Pick<FactoryEvent, "title" | "detail" | "tone"> {
  switch (d.type) {
    case "tool_use": {
      const target = String(d.target ?? "");
      const isCmd = d.tool === "bash";
      const shown = isCmd ? firstLine(target.replace(/\s+/g, " "), 140) : shortPath(target);
      const failed = d.status && d.status !== "completed";
      return { title: `${d.tool ?? "tool"} ${shown}`.trim() + (failed ? ` (${d.status})` : ""),
        detail: target.length > 140 || isCmd ? target : undefined, tone: failed ? "warn" : "neutral" };
    }
    case "step_start": return { title: "Step started", tone: "neutral" };
    case "step_finish": {
      const t = d.tokens ?? {};
      const cached = t.cache?.read ? `, ${ktok(t.cache.read)} cached` : "";
      return { title: `Step done · ${ktok(t.total)} tok${cached}${d.reason ? " · " + d.reason : ""}`, tone: "neutral" };
    }
    case "text": return { title: firstLine(d.text, 200), detail: String(d.text ?? "").length > 200 || String(d.text ?? "").includes("\n") ? d.text : undefined, tone: "neutral" };
    default: {
      const rest = { ...d }; delete rest.task; delete rest.stage;
      return { title: human(d.type ?? "agent event"), detail: JSON.stringify(rest, null, 2), tone: "neutral" };
    }
  }
}

function describe(type: string, d: Record<string, any>): Omit<FactoryEvent, keyof RawEvent | "id" | "task"> {
  const m = (title: string, tone: Tone = "neutral", detail?: string) => ({ category: "milestone" as const, title, tone, detail });
  switch (type) {
    case "run_started": return m("Run started", "info", d.run_id ? `run ${d.run_id}` : undefined);
    case "run_resumed": return m(`Run resumed at ${human(d.stage)}`, "info");
    case "run_stopped": return m(`Run stopped by the operator${d.stage ? " at " + human(d.stage) : ""}`, "warn", d.task ? `${d.task} restarts from its base commit on resume` : undefined);
    case "run_finished": return m(`Run finished: ${d.done ?? "?"} of ${d.total ?? "?"} tasks done`, (d.skipped?.length ? "warn" : "ok"),
      d.skipped?.length ? `Skipped: ${d.skipped.join(", ")}` : undefined);
    case "run_frozen": return m(`Frozen at ${short(d.head)}: ${d.done ?? "?"} of ${d.total ?? "?"} done, ${d.pushed ? "pushed" : "not pushed"}`, d.pushed ? "ok" : "bad");
    case "stage_changed": return m(`Stage ${human(d.previous)} → ${human(d.stage)}`, d.stage === "FAILED" ? "bad" : "info");
    case "phase_changed": return m(`Deadline phase ${human(d.previous)} → ${human(d.phase)}`, d.phase === "LOCKDOWN" ? "bad" : "warn");
    case "lockdown_started": return m("Lockdown: stopping work and securing the last green commit", "bad");
    case "deadline_stop": return m(`Deadline: not starting ${d.task ?? d.stage ?? "more work"} (${human(d.phase)})`, "warn");
    case "git_setup": return m(`Repo ready on ${d.branch} at ${short(d.base_commit_sha)}`, "neutral",
      d.original_tests != null ? `${plural(d.original_tests, "existing test file")}` : undefined);
    case "scout": return m(`Scout: ${firstLine(d.message)}`);
    case "plan_ready": return m(`Plan ready: ${plural(d.tasks?.length ?? 0, "task")}, ${plural(d.contracts ?? 0, "contract")}`, "info",
      d.tasks?.length ? d.tasks.join(", ") : undefined);
    case "plan_auto_resolved": return m(`Plan accepted with ${plural(d.resolved?.length ?? 0, "auto-resolved point")}${d.origin ? " for " + d.origin : ""}`, "warn", (d.resolved ?? []).join("\n") || undefined);
    case "ui_kit_rules": return m(`UI library rules found: ${(d.kits ?? []).map((k: any) => k.package).join(", ")}`, "neutral");
    case "trail_committed": return m(`Run trail committed to main (${d.files ?? 0} files, ${d.reason ?? ""})`, d.pushed ? "info" : "warn");
    case "github_issue": return m(`New story from GitHub issue #${d.number}: ${d.title ?? ""}`, "info", d.cr ? `queued as ${d.cr}` : undefined);
    case "github_issues_baseline": return m(`Watching GitHub issues (${(d.open ?? []).length} already open${d.include_existing ? ", included" : ", left alone"})`, "neutral");
    case "browser_check": return d.skipped || d.error ? m(`Browser check skipped: ${d.skipped ?? d.error}`, "warn") : m(`Browser check: ${d.pages} page(s), ${d.errors} browser error(s)`, d.errors ? "warn" : "info", d.testids_missing?.length ? `test ids not reached: ${d.testids_missing.join(", ")}` : undefined);
    case "plan_rejected": return m(`Plan rejected (attempt ${d.attempt ?? "?"})${d.origin ? " for " + d.origin : ""}`, "warn",
      Array.isArray(d.errors) ? d.errors.join("\n") : undefined);
    case "delta_plan_ready": return m(`${!d.origin || d.origin === "initial" ? "Re-plan" : "Plan for " + d.origin}: ${plural(d.tasks?.length ?? 0, "new task")}${d.cancel?.length ? `, cancels ${d.cancel.join(", ")}` : ""}`, "info",
      d.tasks?.length ? d.tasks.join(", ") : undefined);
    case "git_lock_cleared": return m("Cleared a stale git lock", "warn");
    case "replan_failed": return m("Re-plan failed", "bad", Array.isArray(d.errors) ? d.errors.join("\n") : JSON.stringify(d.errors));
    case "task_status": return m(`${human(d.status)}${d.retry ? ` (retry ${d.retry})` : ""}${d.title ? ": " + d.title : ""}`,
      d.status === "DONE" ? "ok" : d.status === "FAILED" ? "bad" : d.status === "SKIPPED" || d.status === "NEEDS_REPLAN" ? "warn" : "info");
    case "task_failed_check": return m(`Check failed (attempt ${(d.attempt ?? 0) + 1}): ${firstLine(d.excerpt, 120)}`, "warn", d.excerpt);
    case "task_interrupted": return m(`Interrupted by ${d.cr}`, "warn");
    case "rollback": return m(`Rolled back to ${short(d.sha)}`, "warn", d.reason);
    case "test_run": {
      if (typeof d.passed === "number") {        // scout baseline: counts plus the exit code
        const ok = d.exit_code === 0 && !d.failed;
        const what = d.coarse ? `exit ${d.exit_code} (no per-test counts)` : `${d.passed} passed, ${d.failed ?? 0} failed`;
        return m(`Baseline ${d.stack ?? ""}: ${what}`, ok ? "ok" : "bad");
      }
      const regs = d.regressions?.length ?? 0, nf = d.new_failures?.length ?? 0;
      const summary = `${d.n_passed ?? 0} passed, ${d.n_failed ?? 0} failed${regs ? `, ${plural(regs, "regression")}` : ""}`;
      const detail = [...(d.reasons ?? []), ...(regs ? ["Regressions:", ...d.regressions] : []), ...(nf ? ["New failures:", ...d.new_failures] : [])].join("\n");
      return m(`Tests ${d.passed ? "passed" : "failed"}: ${summary}`, d.passed ? "ok" : "bad", detail || undefined);
    }
    case "commit": return m(`Committed ${short(d.sha)} ${firstLine(d.message, 100)}`, "ok");
    case "push": return m(`Pushed ${short(d.sha)}${d.attempt > 1 ? ` (attempt ${d.attempt})` : ""}`, "ok");
    case "reset": return m(`Reset to ${short(d.sha)}`, "warn");
    case "report_published": return m(`Run report ${d.pushed ? "pushed" : "written"} to ${d.branch} (${short(d.sha)})`, "info");
    case "qa_started": return m(`QA round ${d.round} started on ${plural(d.files?.length ?? 0, "file")}`, "info", d.files?.length ? d.files.join("\n") : undefined);
    case "qa_test_dropped": return m(`QA dropped ${d.tests?.length ? plural(d.tests.length, "test") + " in " : ""}${shortPath(String(d.file ?? "?"))}`, "warn", d.reason);
    case "qa_fix_round": return m(`QA fix round ${d.round}: ${d.failing_before ?? 0} → ${d.failing_after ?? 0} failing${d.kept ? ", kept" : ", rolled back"}`, d.kept ? "ok" : "warn");
    case "qa_known_gaps": return m(`QA: ${plural(d.gaps?.length ?? 0, "spec test")} still failing (known gaps)`, "warn", d.gaps?.length ? d.gaps.map((g: { id: string; reason: string }) => `${g.id}: ${g.reason}`).join("\n") : undefined);
    case "tests_required": return m("Gate: the change has no tests, running QA again", "warn");
    case "gate_fix": return m(`Gate fix ${d.shipped ? "shipped" : "not shipped"}`, d.shipped ? "ok" : "warn");
    case "qa_report": return m(d.skipped_reason ? `QA round ${d.round}: skipped` : `QA round ${d.round}: ${plural(d.tests_written ?? 0, "test")} written, ${d.tests_kept?.length ?? 0} kept`,
      "neutral", d.skipped_reason || d.triage || undefined);
    case "gate_report": {
      const bad = !d.suite_ok || (d.blockers ?? 0) > 0 || (d.contracts_missing?.length ?? 0) > 0;
      return m(`Gate ${bad ? "failed" : "passed"}: ${plural(d.blockers ?? 0, "blocker")}, ${plural(d.warnings ?? 0, "warning")}`, bad ? "bad" : "ok",
        [d.contracts_missing?.length ? `Missing contracts: ${d.contracts_missing.join(", ")}` : "", d.llm_review ? `Review: ${d.llm_review}` : ""].filter(Boolean).join("\n") || undefined);
    }
    case "cr_received": return m(`Change request ${d.cr} received`, "info");
    case "cr_duplicate": return m(`Change request ${d.cr} ignored: duplicate`, "neutral");
    case "cr_failed": return m(`Change request ${d.cr} failed`, "bad", d.error);
    case "cr_planning": return m(`Planning change request ${d.cr}`, "info");
    case "cr_absorbed": return m(`Change request ${d.cr} absorbed${d.tasks?.length ? ` as ${d.tasks.join(", ")}` : ""}`, "ok");
    case "cr_waiting": return m(`Change request ${d.cr} waits for ${d.task ?? "the current task"} to finish`, "neutral");
    case "cr_deferred": return m(`Change request ${d.cr} deferred: ${d.reason ?? human(d.phase)}`, "warn");
    case "escalation_requested": return m(`Needs an answer: ${firstLine(d.question, 140)}`, "warn", d.question);
    case "escalation_resolved": return m(d.auto_resolved ? `Escalation auto-resolved (${d.reason ?? "timeout"})` : "Escalation answered", "neutral", d.response);
    case "human_input": return m(`Operator input: ${human(d.kind)}`, "info", d.response);
    case "agent_started": return { category: "agent", title: `${human(d.agent)} agent started (${d.tier} tier)`, tone: "neutral" };
    case "agent_finished": {
      const bad = d.exit_code !== 0 || d.timed_out || d.budget_exhausted;
      const why = d.timed_out ? "timed out" : d.budget_exhausted ? "budget exhausted" : d.cancelled ? "cancelled" : `exit ${d.exit_code}`;
      return { category: "agent", title: `Agent finished in ${d.duration_s ?? "?"}s, ${why}`, tone: bad ? "bad" : d.cancelled ? "warn" : "neutral" };
    }
    case "agent_event": return { category: "agent", ...agentEvent(d) };
    case "llm_call": {
      const bad = (d.status ?? 200) >= 400 || !!d.error;
      const model = String(d.model ?? "").split("/").pop();
      return { category: "llm", tone: bad ? "bad" : "neutral", detail: d.error || undefined,
        title: `${model} · ${ktok(d.prompt_tokens)}+${ktok(d.completion_tokens)} tok · $${Number(d.cost_usd ?? 0).toFixed(4)} · ${secs(d.latency_ms)}${bad ? ` · HTTP ${d.status}` : ""}${d.failovers ? ` · ${d.failovers} failover` : ""}` };
    }
    case "failover": return m(`Model failover ${String(d.from).split("/").pop()} → ${String(d.to).split("/").pop()} (HTTP ${d.status})`, "warn");
    case "budget_exhausted": return m(`Budget exhausted: ${d.reason}`, "bad");
    case "telemetry_sent": return m(`Telemetry ${d.ok ? "sent" : "failed"}${d.status ? ` (HTTP ${d.status})` : ""}`, d.ok ? "neutral" : "warn");
    case "error": return m(`Error${d.where ? " in " + human(d.where) : ""}: ${firstLine(d.message, 140)}`, "bad",
      [d.message, d.traceback].filter(Boolean).join("\n\n"));
    default: return m(human(type), "neutral", JSON.stringify(d, null, 2));
  }
}

let seq = 0;
export function toFactoryEvent(raw: RawEvent): FactoryEvent {
  const d = raw.data ?? {};
  const task = typeof d.task === "string" && d.task ? d.task : undefined;
  return { ...raw, data: d, id: ++seq, task, ...describe(raw.type, d) };
}

/** Stable identity for de-duplicating the server's replay after a reconnect. */
export const eventKey = (e: RawEvent) => `${e.ts}|${e.type}|${JSON.stringify(e.data).length}`;

/** Problems: anything an operator should look at. */
export const isProblem = (e: FactoryEvent) => e.tone === "bad" || e.tone === "warn";

/** Plain-text line for copying. */
export const eventLine = (e: FactoryEvent) =>
  `${e.ts} ${e.task ? `[${e.task}] ` : ""}${e.title}${e.detail ? "\n    " + e.detail.replace(/\n/g, "\n    ") : ""}`;
