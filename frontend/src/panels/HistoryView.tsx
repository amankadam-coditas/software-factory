import { useState } from "react";
import { ChevronRight, CircleAlert, History, RotateCw, Shuffle } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Empty } from "@/components/ui/empty";
import { Skeleton } from "@/components/ui/skeleton";
import { Segmented } from "@/components/ui/tabs";
import { Tip } from "@/components/ui/tooltip";
import { fetchHistory, fetchUsage } from "@/lib/api";
import { cn } from "@/lib/cn";
import { ago, sentence, usd } from "@/lib/format";
import { Sha } from "@/lib/remote";
import type { RunOutcome, RunSummary, Tone } from "@/lib/types";
import { useFetched } from "@/lib/useFetched";
import { useNow, type useControlRoom } from "@/lib/useControlRoom";
import { FailoverRoutes, ModelSpendTable, compact } from "./ModelSpend";

export const OUTCOME: Record<RunOutcome, { label: string; tone: Tone; hint: string }> = {
  running: { label: "Running", tone: "info", hint: "This run is in progress." },
  finished: { label: "Delivered", tone: "ok", hint: "Every task ended and the work was pushed; the run then listened for change requests." },
  done: { label: "Done", tone: "ok", hint: "The run completed." },
  failed: { label: "Failed", tone: "bad", hint: "The run stopped on an error." },
  frozen: { label: "Frozen", tone: "warn", hint: "The code freeze deadline ended the run." },
  stopped: { label: "Stopped", tone: "neutral", hint: "An operator stopped the run. It can be resumed while it is the latest run." },
  budget: { label: "Out of budget", tone: "bad", hint: "The spend limit ended the run." },
  interrupted: { label: "Interrupted", tone: "warn", hint: "The factory process ended mid-run (a crash, Ctrl+C or a server restart) without stopping cleanly." },
};

/** "45s", "7m 30s", "2h 05m". */
export function duration(from: string, to: string | number): string {
  const s = Math.max(0, Math.round(((typeof to === "number" ? to : Date.parse(to)) - Date.parse(from)) / 1000));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
  return `${Math.floor(s / 3600)}h ${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}m`;
}

function Fact({ label, children, tone }: { label: string; children: React.ReactNode; tone?: "bad" }) {
  return (
    <div className="flex min-w-0 flex-col">
      <span className="truncate text-caption text-muted-foreground">{label}</span>
      <span className={cn("truncate text-body font-medium tabular-nums", tone === "bad" && "text-destructive")}>{children}</span>
    </div>
  );
}

function RunDetail({ r, now }: { r: RunSummary; now: number }) {
  return (
    <div className="flex flex-col gap-4 border-t border-border bg-surface-hover/40 px-4 py-4 sm:pl-10">
      {r.feature && <p className="text-body whitespace-pre-wrap">{r.feature}</p>}
      {r.error && (
        <div className="flex gap-2 rounded-lg bg-destructive/10 px-3 py-2 text-caption text-destructive">
          <CircleAlert className="mt-0.5 size-3.5 shrink-0" />
          <span className="min-w-0 break-words whitespace-pre-wrap">{r.error}</span>
        </div>
      )}
      <div className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-4 lg:grid-cols-6">
        <Fact label="Started">{new Date(r.started_at).toLocaleString()}</Fact>
        <Fact label={r.outcome === "running" ? "Running for" : "Took"}>{duration(r.started_at, r.outcome === "running" ? now : r.ended_at)}</Fact>
        <Fact label="Last stage">{r.stage ? sentence(r.stage) : "—"}</Fact>
        <Fact label="Tasks done">{r.tasks_total ? `${r.tasks_done} / ${r.tasks_total}` : "—"}</Fact>
        <Fact label="Failed / skipped" tone={r.tasks_failed ? "bad" : undefined}>{r.tasks_failed} / {r.tasks_skipped}</Fact>
        <Fact label="Commits">{r.commits}</Fact>
        <Fact label="Last pushed">{r.last_pushed_sha ? <Sha sha={r.last_pushed_sha} pushed /> : "—"}</Fact>
        <Fact label="Cost">{usd(r.cost_usd, 4)}</Fact>
        <Fact label="LLM calls">{r.calls}</Fact>
        <Fact label="Tokens in / out"><span title={`${r.prompt_tokens.toLocaleString()} / ${r.completion_tokens.toLocaleString()}`}>{compact(r.prompt_tokens)} / {compact(r.completion_tokens)}</span></Fact>
        <Fact label="LLM errors" tone={r.llm_errors ? "bad" : undefined}>{r.llm_errors}</Fact>
        <Fact label="Stops / resumes">{r.stops} / {r.resumes}</Fact>
        <Fact label="Escalations">{r.escalations}</Fact>
        <Fact label="Change requests">{r.change_requests}</Fact>
        <Fact label="Run id"><span className="font-mono text-caption">{r.run_id}</span></Fact>
      </div>
      <div className="flex flex-col gap-2">
        <h3 className="text-caption font-medium text-muted-foreground">Spend by model</h3>
        <div className="px-4"><ModelSpendTable models={r.models} /></div>
      </div>
      <div className="flex flex-col gap-2">
        <h3 className="text-caption font-medium text-muted-foreground">Failovers</h3>
        <FailoverRoutes routes={r.failover_routes} now={now} />
      </div>
    </div>
  );
}

function RunRow({ r, open, onToggle, now }: { r: RunSummary; open: boolean; onToggle: () => void; now: number }) {
  const o = OUTCOME[r.outcome] ?? OUTCOME.interrupted;
  const title = r.feature?.split("\n")[0] || `Run ${r.run_id}`;
  return (
    <li className="border-b border-border last:border-0">
      <button type="button" onClick={onToggle} aria-expanded={open}
        className="flex min-h-12 w-full cursor-pointer items-center gap-3 px-4 py-2 text-left outline-none transition-[background-color] duration-150 ease-ui-out hover:bg-surface-hover focus-visible:bg-surface-hover focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:ring-inset">
        <ChevronRight className={cn("size-4 shrink-0 text-muted-foreground transition-transform duration-150 motion-reduce:transition-none", open && "rotate-90")} />
        <span className="w-28 shrink-0"><Tip label={o.hint}><Badge tone={o.tone} dot={r.outcome === "running"}>{o.label}</Badge></Tip></span>
        <span className="flex min-w-0 flex-1 flex-col">
          <span className={cn("truncate text-body", !r.feature && "text-muted-foreground")} title={r.feature ?? undefined}>
            {title}{r.current && <Badge tone="info" className="ml-2 align-middle">Latest</Badge>}
          </span>
          <span className="truncate text-caption text-muted-foreground">
            {ago(r.started_at, now)} · {r.outcome === "running" ? `running ${duration(r.started_at, now)}` : `took ${duration(r.started_at, r.ended_at)}`}
          </span>
        </span>
        <span className="hidden w-16 shrink-0 text-right text-caption tabular-nums text-muted-foreground sm:block">
          {r.tasks_total ? `${r.tasks_done}/${r.tasks_total} tasks` : "no plan"}
        </span>
        <span className="hidden w-10 shrink-0 justify-end sm:flex">
          {r.failovers > 0 && (
            <Tip label={`${r.failovers} ${r.failovers === 1 ? "failover" : "failovers"}`}>
              <span className="inline-flex items-center gap-0.5 text-caption tabular-nums text-warning"><Shuffle className="size-3" />{r.failovers}</span>
            </Tip>
          )}
        </span>
        <span className="w-16 shrink-0 text-right text-body font-medium tabular-nums">{usd(r.cost_usd)}</span>
      </button>
      {open && <RunDetail r={r} now={now} />}
    </li>
  );
}

function Summary({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-1 bg-surface px-4 py-3">
      <span className="truncate text-caption text-muted-foreground">{label}</span>
      <span className="flex h-8 items-center truncate text-display-sm font-semibold tabular-nums">{children}</span>
    </div>
  );
}

export function HistoryView({ cr, sel, onSel }: { cr: ReturnType<typeof useControlRoom>; sel?: string; onSel: (runId: string | undefined) => void }) {
  const now = useNow();
  const st = cr.state;
  // Refetch when anything a history row shows can have changed: a new run, a call, a stage.
  const key = [st?.repo, st?.run_id, st?.stage, st?.running, st?.ledger?.calls, st?.ledger?.failovers, st?.tasks?.filter((t) => t.status === "DONE").length].join("|");
  const hist = useFetched(fetchHistory, key);
  const runs = hist.data?.runs ?? [];
  const latest = runs.find((r) => r.current) ?? runs[0];
  const [scope, setScope] = useState<"run" | "all">("run");
  const eff = scope === "run" && latest ? "run" : "all";
  const all = useFetched(() => fetchUsage(), key, eff === "all");
  const usage = eff === "run" ? latest && { models: latest.models, failover_routes: latest.failover_routes } : all.data;
  const ended = runs.filter((r) => r.outcome !== "running");
  const good = ended.filter((r) => r.outcome === "finished" || r.outcome === "done").length;

  if (hist.loading) {
    return <Card><div className="flex flex-col gap-2 p-4">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-8 w-full" />)}</div></Card>;
  }
  if (hist.error && !hist.data) {
    return (
      <Card>
        <Empty icon={CircleAlert} title="Couldn't load run history" description={hist.error}>
          <Button variant="outline" size="sm" onClick={hist.retry}><RotateCw />Retry</Button>
        </Empty>
      </Card>
    );
  }
  if (!runs.length) {
    return <Card><Empty icon={History} title="No runs yet" description="Each run of this project is listed here with its outcome, cost and the models it used." /></Card>;
  }
  return (
    <>
      <Card className="grid grid-cols-2 gap-px bg-border lg:grid-cols-4">
        <Summary label="Runs">{runs.length}</Summary>
        <Summary label="Delivered">
          {ended.length ? <>{good}<span className="text-title font-normal text-muted-foreground">&nbsp;/ {ended.length} ended</span></> : "—"}
        </Summary>
        <Summary label="Total spend">{usd(hist.data?.total_cost_usd ?? 0)}</Summary>
        <Summary label="Average per run">{usd((hist.data?.total_cost_usd ?? 0) / runs.length)}</Summary>
      </Card>

      <Card>
        <CardHeader title="Spend by model">
          <Segmented value={eff} onValueChange={setScope} items={[{ value: "run", label: "Latest run" }, { value: "all", label: "All runs" }]} />
        </CardHeader>
        <CardContent className="flex flex-col gap-5">
          {!usage ? (
            all.error ? <p className="text-caption text-destructive">{all.error}</p> : <Skeleton className="h-16 w-full" />
          ) : (
            <>
              <ModelSpendTable models={usage.models} />
              <div className="flex flex-col gap-2">
                <h3 className="text-caption font-medium text-muted-foreground">Failovers</h3>
                <FailoverRoutes routes={usage.failover_routes} now={now} />
              </div>
            </>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader title="Runs" count={runs.length}>
          {hist.error && <Tip label={hist.error}><span className="text-caption text-destructive">Couldn't refresh</span></Tip>}
        </CardHeader>
        <ul>
          {runs.map((r) => (
            <RunRow key={r.run_id} r={r} now={now} open={sel === r.run_id} onToggle={() => onSel(sel === r.run_id ? undefined : r.run_id)} />
          ))}
        </ul>
      </Card>
    </>
  );
}
