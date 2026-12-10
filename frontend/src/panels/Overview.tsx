import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/cn";
import { phaseTone, sentence, stageTone } from "@/lib/format";
import type { useControlRoom } from "@/lib/useControlRoom";
import { TasksCard } from "./TasksCard";
import { RunProgress } from "./RunProgress";
import type { RunControlsApi } from "./RunControls";
import type { View } from "./Sidebar";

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

export function Overview({ cr, ctl, onView, onOpenTask }: { cr: ReturnType<typeof useControlRoom>; ctl: RunControlsApi; onView: (v: View) => void; onOpenTask: (id: string) => void }) {
  const st = cr.state, l = st?.ledger ?? {}, b = st?.budget ?? {}, loaded = cr.loaded;
  const stage = st?.stage || "IDLE", phase = st?.deadline?.phase || "NORMAL";
  const max = b.max_usd || 0, cost = l.cost_usd || 0;
  const pct = max > 0 ? Math.min(100, (cost / max) * 100) : 0;
  const reservePct = max > 0 ? Math.max(0, ((max - (b.reserve_usd || 0)) / max) * 100) : 100;
  const reg = st?.tests_regressions || 0;
  return (
    <>
      <RunProgress cr={cr} ctl={ctl} onOpenTask={onOpenTask} onOpenLog={() => onView("log")} />
      <Card className="grid grid-cols-2 gap-px bg-border lg:grid-cols-5 [&>*:last-child]:col-span-2 lg:[&>*:last-child]:col-span-1">
        <Kpi label="Stage" loaded={loaded}><Badge tone={stageTone(stage)} dot className="h-6 px-2.5 text-label">{sentence(stage)}</Badge></Kpi>
        <Kpi label="Deadline phase" loaded={loaded}><Badge tone={phaseTone(phase)} dot className="h-6 px-2.5 text-label">{sentence(phase)}</Badge></Kpi>
        <Kpi label="Interventions" loaded={loaded}>{st?.human_interventions || 0}</Kpi>
        <Kpi label="Cost" loaded={loaded}>${cost.toFixed(2)}</Kpi>
        <Kpi label="Regressions" loaded={loaded} tone={reg > 0 ? "bad" : undefined}>{reg}</Kpi>
      </Card>

      <TasksCard tasks={st?.tasks} loaded={loaded} limit={8} onOpen={onOpenTask} />
      {(st?.tasks?.length ?? 0) > 8 && <div className="-mt-2 flex justify-end"><Button variant="ghost" size="sm" onClick={() => onView("tasks")}>View all tasks</Button></div>}

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader title="Tests" />
          <CardContent className="grid grid-cols-2 gap-4 sm:grid-cols-3">
            <Stat label="Baseline passed" value={st?.tests_baseline_passed || 0} />
            <Stat label="Current passed" value={st?.tests_current_passed || 0} />
            <Stat label="Current failed" value={st?.tests_current_failed || 0} tone={(st?.tests_current_failed || 0) > 0 ? "bad" : undefined} />
            <Stat label="Regressions" value={reg} tone={reg > 0 ? "bad" : undefined} />
            <Stat label="QA tests added" value={st?.qa_tests_added || 0} />
          </CardContent>
        </Card>
        <Card>
          <CardHeader title="Spend" />
          <CardContent className="flex flex-col gap-4">
            <div className="grid grid-cols-2 gap-4 xl:grid-cols-4">
              <Stat label="Tokens" value={<span title={(l.total_tokens || 0).toLocaleString()}>{Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 }).format(l.total_tokens || 0)}</span>} />
              <Stat label="Cost" value={`$${cost.toFixed(4)}`} />
              <Stat label="LLM calls" value={l.calls || 0} />
              <Stat label="Failovers" value={l.failovers || 0} />
            </div>
            <div>
              <div className="relative h-2 rounded-full bg-muted" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)} aria-label="Budget used">
                <div className="absolute inset-y-0 left-0 rounded-full bg-chart-1 transition-[width] duration-300 ease-ui-out motion-reduce:transition-none" style={{ width: pct + "%" }} />
                {max > 0 && <div className="absolute -top-0.5 -bottom-0.5 w-0.5 rounded-full bg-warning" style={{ left: reservePct + "%" }} />}
              </div>
              <p className="mt-2 text-caption text-muted-foreground">
                {max > 0 ? `Budget $${max.toFixed(2)} · change-request reserve starts at $${(max - (b.reserve_usd || 0)).toFixed(2)}` : "No budget set"}
              </p>
            </div>
          </CardContent>
        </Card>
      </div>
    </>
  );
}
