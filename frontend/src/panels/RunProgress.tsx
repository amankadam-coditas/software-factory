import { useMemo } from "react";
import { Check, ChevronRight, CircleAlert, Hourglass, ListTree, Pause } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { cn } from "@/lib/cn";
import { fmtSecs, sentence } from "@/lib/format";
import type { FactoryEvent } from "@/lib/events";
import { useNow, type ControlRoom } from "@/lib/useControlRoom";
import { EventRow } from "./EventList";
import { ResumeButton, type RunControlsApi } from "./RunControls";

const STEPS = [
  { label: "Scout", stages: ["SCOUT"] },
  { label: "Plan", stages: ["PLAN"] },
  { label: "Build & verify", stages: ["BUILD", "VERIFY"] },
  { label: "QA", stages: ["QA"] },
  { label: "Gate", stages: ["GATE"] },
  { label: "Listen", stages: ["LISTEN"] },
] as const;
type StepState = "done" | "active" | "waiting" | "failed" | "paused" | "todo";

const stepOf = (stage?: string) => STEPS.findIndex((s) => (s.stages as readonly string[]).includes(stage ?? ""));

/** Where the pipeline is. FAILED and WAITING_FOR_HUMAN pin to the stage they interrupted. */
export function pipeline(stage: string, events: FactoryEvent[]): { idx: number; status: StepState; sub?: string } {
  if (stage === "DONE") return { idx: STEPS.length, status: "done" };
  const i = stepOf(stage);
  if (i >= 0) return { idx: i, status: "active", sub: stage === "VERIFY" ? "Verifying" : stage === "BUILD" ? "Building" : undefined };
  if (stage === "FAILED" || stage === "WAITING_FOR_HUMAN") {
    const last = [...events].reverse().find((e) => e.type === "stage_changed" && e.data.stage === stage);
    return { idx: stepOf(last?.data.previous), status: stage === "FAILED" ? "failed" : "waiting" };
  }
  return { idx: -1, status: "todo" };
}

function ago(ts: string, now: number) {
  const s = Math.max(0, Math.round((now - Date.parse(ts)) / 1000));
  return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.floor(s / 60)}m ago` : `${Math.floor(s / 3600)}h ago`;
}

export function RunProgress({ cr, ctl, onOpenTask, onOpenLog }: { cr: ControlRoom; ctl: RunControlsApi; onOpenTask: (id: string) => void; onOpenLog: () => void }) {
  const now = useNow();
  const st = cr.state, events = cr.events;
  const stage = st?.stage || "IDLE";
  const stopped = !!st?.resumable;
  const p0 = useMemo(() => pipeline(stage, events), [stage, events]);
  const p = stopped && p0.status === "active" ? { ...p0, status: "paused" as const } : p0;
  const tasks = st?.tasks ?? [];
  const done = tasks.filter((t) => t.status === "DONE").length;
  const current = st?.current_task_id ? tasks.find((t) => t.id === st.current_task_id) : undefined;
  const latest = useMemo(() => {
    for (let i = events.length - 1; i >= 0; i--) {
      const e = events[i];
      if (current ? e.task === current.id && e.category !== "llm" : e.category === "milestone") return e;
    }
  }, [events, current]);
  const milestones = useMemo(() => events.filter((e) => e.category === "milestone").slice(-6).reverse(), [events]);
  const started = st?.started_at ? Date.parse(st.started_at) : null;
  const idle = stage === "IDLE" && !st?.run_id;

  return (
    <Card>
      <CardHeader title="Run">
        {stopped && <Badge tone="warn">Stopped</Badge>}
        {started && st?.running && <span className="text-caption tabular-nums text-muted-foreground">Running for {fmtSecs((now - started) / 1000)}</span>}
        {!!tasks.length && <span className="text-caption tabular-nums text-muted-foreground">{done} of {tasks.length} tasks done</span>}
      </CardHeader>

      <ol className="flex items-center gap-1 overflow-x-auto px-4 pt-4 pb-3 [scrollbar-width:none]" aria-label="Pipeline">
        {STEPS.map((s, i) => {
          const state: StepState = i < p.idx ? "done" : i === p.idx ? p.status : "todo";
          return (
            <li key={s.label} className="flex min-w-0 flex-1 items-center gap-1" aria-current={state === "active" ? "step" : undefined}>
              <div className={cn("flex h-7 min-w-0 flex-1 items-center gap-1.5 rounded-md px-2 text-label whitespace-nowrap",
                state === "done" && "text-muted-foreground",
                state === "active" && "bg-brand/10 font-medium text-brand",
                state === "waiting" && "bg-warning/15 font-medium text-warning",
                state === "paused" && "bg-muted font-medium text-foreground",
                state === "failed" && "bg-destructive/10 font-medium text-destructive",
                state === "todo" && "text-faint-foreground")}>
                {state === "done" ? <Check className="size-3.5 shrink-0 text-success" />
                  : state === "failed" ? <CircleAlert className="size-3.5 shrink-0" />
                  : state === "waiting" ? <Hourglass className="size-3.5 shrink-0" />
                  : state === "paused" ? <Pause className="size-3.5 shrink-0" />
                  : <span className={cn("size-1.5 shrink-0 rounded-full bg-current", state === "active" && "animate-pulse")} />}
                <span className="truncate">{(state === "active" || state === "paused") && p.sub ? p.sub : s.label}</span>
              </div>
              {i < STEPS.length - 1 && <ChevronRight className="size-3 shrink-0 text-faint-foreground" aria-hidden />}
            </li>
          );
        })}
      </ol>

      {tasks.length > 0 && (
        <div className="mx-4 h-1 overflow-hidden rounded-full bg-muted" role="progressbar" aria-label="Tasks done" aria-valuemin={0} aria-valuemax={tasks.length} aria-valuenow={done}>
          <div className="h-full rounded-full bg-success transition-[width] duration-300 ease-ui-out motion-reduce:transition-none" style={{ width: `${(done / tasks.length) * 100}%` }} />
        </div>
      )}

      {stopped && (
        <div className="mx-4 mt-3 flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg bg-muted/60 px-3 py-2.5">
          <Pause className="size-4 shrink-0 text-muted-foreground" />
          <div className="min-w-0 flex-1 text-label">
            <div className="font-medium">Stopped at {sentence(stage)}</div>
            <div className="text-muted-foreground">{current ? `${current.id} restarts from its base commit when you resume.` : "Resume to continue from here."}</div>
          </div>
          <ResumeButton ctl={ctl} />
          {ctl.err && <p className="basis-full text-caption text-destructive" role="alert">{ctl.err}</p>}
        </div>
      )}

      <div className="flex flex-col gap-1 px-4 py-3">
        <span className="text-caption text-muted-foreground">{current ? (stopped ? "Was working on" : "Now working on") : idle ? "Status" : "Latest"}</span>
        {current ? (
          <button type="button" onClick={() => onOpenTask(current.id)}
            className="group -mx-2 flex min-w-0 cursor-pointer items-center gap-2 rounded-md px-2 py-1 text-left outline-none hover:bg-surface-hover focus-visible:ring-3 focus-visible:ring-ring/50">
            <span className="font-mono text-caption text-muted-foreground">{current.id}</span>
            <span className="min-w-0 flex-1 truncate text-body font-medium">{current.title}</span>
            <span className="shrink-0 text-caption text-muted-foreground">{stopped && ["RUNNING", "VERIFYING"].includes(current.status) ? "Interrupted" : sentence(current.status)}{current.retries ? ` · retry ${current.retries}` : ""}</span>
            <ChevronRight className="size-3.5 shrink-0 text-faint-foreground group-hover:text-foreground" />
          </button>
        ) : (
          <span className="text-body text-foreground">{idle ? "No run yet. Start one with N." : latest?.title ?? sentence(stage)}</span>
        )}
        {current && latest && (
          <span className="flex min-w-0 items-center gap-1.5 text-label text-muted-foreground">
            <span className="min-w-0 truncate">{latest.title}</span>
            <span className="shrink-0 tabular-nums text-faint-foreground">· {ago(latest.ts, now)}</span>
          </span>
        )}
      </div>

      {milestones.length > 0 && (
        <div className="border-t border-border">
          <div className="flex h-9 items-center px-4">
            <span className="text-caption font-medium text-muted-foreground">Recent milestones</span>
            <Button variant="ghost" size="xs" className="ml-auto" onClick={onOpenLog}><ListTree />Open log</Button>
          </div>
          <ul className="pb-1.5">{milestones.map((e) => <EventRow key={e.id} e={e} onTask={tasks.some((t) => t.id === e.task) ? onOpenTask : undefined} />)}</ul>
        </div>
      )}
    </Card>
  );
}
