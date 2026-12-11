import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/cn";
import { ago, phaseTone, sentence, stageTone, usd } from "@/lib/format";
import { useNow, type useControlRoom } from "@/lib/useControlRoom";
import type { RunStateDto } from "@/lib/types";
import { TasksCard } from "./TasksCard";
import { RunProgress } from "./RunProgress";
import type { RunControlsApi } from "./RunControls";
import type { View } from "./Sidebar";
import { fetchUsage } from "@/lib/api";
import { useFetched } from "@/lib/useFetched";
import { ModelSpendTable } from "./ModelSpend";

function Kpi({ label, children, loaded, tone }: { label: string; children: React.ReactNode; loaded: boolean; tone?: "bad" }) {
  return (
    <div className="flex min-w-0 flex-col gap-1 bg-surface px-4 py-3">
      <span className="truncate text-caption text-muted-foreground">{label}</span>
      {loaded
        ? <span className={cn("flex h-8 items-center truncate text-display-sm font-semibold tabular-nums", tone === "bad" && "text-destructive")}>{children}</span>
        : <Skeleton className="mt-1 h-6 w-16" />}
    </div>
  );
}
function Stat({ label, value, tone }: { label: string; value: React.ReactNode; tone?: "bad" }) {
  return (
    <div className="flex min-w-0 flex-col">
      <span className="truncate text-caption text-muted-foreground">{label}</span>
      <span className={cn("truncate text-title font-semibold tabular-nums", tone === "bad" && "text-destructive")}>{value}</span>
    </div>
  );
}

const NO_RUNNER = /no runnable test command/i;

/** Plain-language "when did tests last run" line, and whether there is anything to count. */
function testsInfo(st: RunStateDto | null, now: number) {
  const last = st?.tests_last_run;
  if (!last) return { ran: false, counted: false, line: "No test suite has run yet." };
  const where = `${sentence(last.stage || "run")}${last.task ? ` (${last.task})` : ""}`;
  const when = last.ts ? ago(last.ts, now) : "";
  const noRunner = (last.reasons ?? []).some((r) => NO_RUNNER.test(r)) && !last.n_passed && !last.n_failed;
  if (noRunner) return { ran: true, counted: false, line: `No runnable test command: only static checks ran · ${where} ${when}` };
  return { ran: true, counted: true, line: `Last ran ${when} at ${where}: ${last.passed === false ? "failed" : "passed"}` };
}

export function Overview({ cr, ctl, onView, onOpenTask }: { cr: ReturnType<typeof useControlRoom>; ctl: RunControlsApi; onView: (v: View) => void; onOpenTask: (id: string) => void }) {
  const now = useNow();
  const st = cr.state, l = st?.ledger ?? {}, b = st?.budget ?? {}, loaded = cr.loaded;
  const stage = st?.stage || "IDLE", phase = st?.deadline?.phase || "NORMAL";
  const max = b.max_usd || 0, cost = l.cost_usd || 0, reserve = b.reserve_usd || 0;
  const pct = max > 0 ? Math.min(100, (cost / max) * 100) : 0;
  const reserveAt = Math.max(0, max - reserve);
  const reservePct = max > 0 ? (reserveAt / max) * 100 : 100;
  const barTone = max > 0 && cost >= max ? "bg-destructive" : max > 0 && cost >= reserveAt ? "bg-warning" : "bg-chart-1";
  const startedMs = st?.started_at ? Date.parse(st.started_at) : NaN;
  const hours = (now - startedMs) / 3.6e6;
  const burn = st?.running && hours > 1 / 60 ? cost / hours : null;
  const reg = st?.tests_regressions || 0;
  const tests = testsInfo(st, now);
  const num = (n: number | undefined, show = tests.counted) => (show ? n || 0 : "—");
  const tasks = st?.tasks ?? [];
  const done = tasks.filter((t) => t.status === "DONE").length;
  const current = st?.current_task_id ? tasks.find((t) => t.id === st.current_task_id) : undefined;
  const usage = useFetched(() => fetchUsage("current"), [st?.repo, st?.run_id, l.calls].join("|"), !!st?.run_id);
  return (
    <>
      <RunProgress cr={cr} ctl={ctl} onOpenTask={onOpenTask} onOpenLog={() => onView("log")} />
      <Card className="grid grid-cols-2 gap-px bg-border lg:grid-cols-5 [&>*:last-child]:col-span-2 lg:[&>*:last-child]:col-span-1">
        <Kpi label="Stage" loaded={loaded}><Badge tone={stageTone(stage)} dot className="h-6 px-2.5 text-label">{sentence(stage)}</Badge></Kpi>
        <Kpi label="Deadline phase" loaded={loaded}><Badge tone={phaseTone(phase)} dot className="h-6 px-2.5 text-label">{sentence(phase)}</Badge></Kpi>
        <Kpi label={current ? `Tasks · on ${current.id}` : "Tasks done"} loaded={loaded}>
          {tasks.length ? <>{done}<span className="text-title font-normal text-muted-foreground">&nbsp;/ {tasks.length}</span></> : "—"}
        </Kpi>
        <Kpi label="Budget used" loaded={loaded} tone={max > 0 && cost >= max ? "bad" : undefined}>
          {max > 0 ? <span title={`${usd(cost, 4)} of ${usd(max)}`}>{Math.round(pct)}%</span> : usd(cost)}
        </Kpi>
        <Kpi label="Regressions" loaded={loaded} tone={reg > 0 ? "bad" : undefined}>{num(reg, tests.ran)}</Kpi>
      </Card>

      {st?.status_text && (
        <Card>
          <CardHeader title="Status report">
            <span className="text-caption text-muted-foreground">
              {st.telemetry?.configured
                ? st.telemetry.last_sent_at ? `Last sent ${ago(st.telemetry.last_sent_at, now)}` : "Not sent yet"
                : "Telemetry endpoint not set; written to .factory/STATUS.md"}
            </span>
          </CardHeader>
          <CardContent>
            <pre className="overflow-x-auto whitespace-pre font-mono text-label leading-relaxed">{st.status_text}</pre>
          </CardContent>
        </Card>
      )}

      <TasksCard tasks={st?.tasks} loaded={loaded} limit={8} onOpen={onOpenTask} />
      {(st?.tasks?.length ?? 0) > 8 && <div className="-mt-2 flex justify-end"><Button variant="ghost" size="sm" onClick={() => onView("tasks")}>View all tasks</Button></div>}

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader title="Tests" />
          <CardContent className="flex flex-col gap-4">
            <div className="grid grid-cols-2 gap-4 sm:grid-cols-3">
              <Stat label="Baseline passed" value={num(st?.tests_baseline_passed, tests.ran && (tests.counted || !!st?.tests_baseline_passed))} />
              <Stat label="Current passed" value={num(st?.tests_current_passed)} />
              <Stat label="Current failed" value={num(st?.tests_current_failed)} tone={(st?.tests_current_failed || 0) > 0 ? "bad" : undefined} />
              <Stat label="Regressions" value={num(reg, tests.ran)} tone={reg > 0 ? "bad" : undefined} />
              <Stat label="QA tests added" value={num(st?.qa_tests_added, tests.ran)} />
            </div>
            <p className="text-caption text-muted-foreground">{tests.line}</p>
          </CardContent>
        </Card>
        <Card>
          <CardHeader title="Spend · this run"><Button variant="ghost" size="sm" onClick={() => onView("history")}>Run history</Button></CardHeader>
          <CardContent className="flex flex-col gap-4">
            <div className="grid grid-cols-2 gap-4 sm:grid-cols-3">
              <Stat label="Cost" value={usd(cost, 4)} />
              <Stat label="Tokens" value={<span title={(l.total_tokens || 0).toLocaleString()}>{Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 }).format(l.total_tokens || 0)}</span>} />
              <Stat label="LLM calls" value={l.calls || 0} />
              <Stat label="Failovers" value={l.failovers || 0} />
              <Stat label="Operator interventions" value={st?.human_interventions || 0} />
              <Stat label="Burn rate" value={burn != null ? `${usd(burn)}/h` : "—"} />
            </div>
            <div>
              <div className="relative h-2 rounded-full bg-muted" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)} aria-label="Budget used">
                <div className={cn("absolute inset-y-0 left-0 rounded-full transition-[width,background-color] duration-300 ease-ui-out motion-reduce:transition-none", barTone)} style={{ width: pct + "%" }} />
                {max > 0 && reserve > 0 && <div className="absolute -top-0.5 -bottom-0.5 w-0.5 rounded-full bg-warning" style={{ left: reservePct + "%" }} />}
              </div>
              <p className="mt-2 text-caption text-muted-foreground">
                {max > 0
                  ? <>{usd(cost)} of {usd(max)} used ({Math.round(pct)}%) · <span className={cn(cost >= max && "text-destructive")}>{usd(Math.max(0, max - cost))} left</span>
                    {reserve > 0 && <> · {cost >= reserveAt ? <span className="text-warning">into the change-request reserve</span> : `reserve for change requests starts at ${usd(reserveAt)}`}</>}</>
                  : "No budget set"}
              </p>
              {(l.project_cost_usd ?? 0) > cost + 0.00005 && (
                <p className="mt-1 text-caption text-muted-foreground">{usd(l.project_cost_usd ?? 0)} across all runs of this project; earlier runs don't count toward this run's budget.</p>
              )}
            </div>
            {!!st?.run_id && (l.calls || 0) > 0 && (
              <div className="flex flex-col gap-2 border-t border-border pt-4">
                <h3 className="text-caption font-medium text-muted-foreground">By model · latest run</h3>
                {usage.data ? <ModelSpendTable models={usage.data.models} compactRows={3} />
                  : usage.error ? <p className="text-caption text-muted-foreground">Model breakdown unavailable: {usage.error}</p>
                  : <Skeleton className="h-8 w-full" />}
              </div>
            )}
          </CardContent>
        </Card>
      </div>
    </>
  );
}
