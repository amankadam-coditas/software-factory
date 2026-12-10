import { Sha } from "@/lib/remote";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Activity, CloudCheck, CloudOff, FileDiff, Loader2, RotateCcw, TriangleAlert } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { DiffView, diffFiles } from "@/components/ui/diff";
import { Empty } from "@/components/ui/empty";
import { Sheet } from "@/components/ui/sheet";
import { Segmented } from "@/components/ui/tabs";
import { TaskStatusIcon } from "@/components/ui/task-status";
import { fetchTask } from "@/lib/api";
import { cn } from "@/lib/cn";
import { toFactoryEvent, type FactoryEvent } from "@/lib/events";
import { sentence, taskTone } from "@/lib/format";
import type { ControlRoom } from "@/lib/useControlRoom";
import type { Task, TaskDetailDto } from "@/lib/types";
import { EventRow } from "./EventList";

type Tab = "details" | "activity" | "changes";

export function TaskDrawer({ taskId, onClose, onOpenTask, cr }: {
  taskId: string | null; onClose: () => void; onOpenTask: (id: string) => void; cr: ControlRoom;
}) {
  const [tab, setTab] = useState<Tab>("details");
  const [detail, setDetail] = useState<TaskDetailDto | null>(null);
  const [legacy, setLegacy] = useState(false);     // server predates /api/tasks/:id
  const [loading, setLoading] = useState(false);
  const task = cr.state?.tasks?.find((t) => t.id === taskId);
  const live = task?.status === "RUNNING" || task?.status === "VERIFYING";

  useEffect(() => { setTab("details"); setDetail(null); }, [taskId]);
  // Refetch when the task moves on; poll while it runs so the work-in-progress diff stays fresh.
  useEffect(() => {
    if (!taskId) return;
    let stop = false;
    const get = async () => {
      setLoading(true);
      try { const d = await fetchTask(taskId); if (!stop) { setDetail(d); setLegacy(false); } }
      catch (e) { if (!stop && /not found/i.test((e as Error).message)) setLegacy(true); }
      if (!stop) setLoading(false);
    };
    void get();
    const t = live ? setInterval(get, 10000) : undefined;
    return () => { stop = true; if (t) clearInterval(t); };
  }, [taskId, task?.status, task?.commit_sha, task?.retries, live]);

  // Server history first (all of it, not just the replay window), then anything newer from the stream.
  const fromServer = useMemo(() => detail?.events
    .filter((e) => !(e.type === "agent_event" && e.data?.type === "step_start"))
    .map(toFactoryEvent) ?? null, [detail]);
  const events = useMemo<FactoryEvent[]>(() => {
    if (!taskId) return [];
    const own = cr.events.filter((e) => e.task === taskId);
    if (!fromServer || !detail) return own;
    const last = detail.events.at(-1)?.ts ?? "";
    return [...fromServer, ...own.filter((e) => e.ts > last)];
  }, [taskId, detail, fromServer, cr.events]);
  const failedCheck = useMemo(() => [...events].reverse().find((e) => e.type === "task_failed_check"), [events]);

  const t: Task | undefined = task ?? detail?.task;
  const usage = detail?.usage;
  const allTasks = cr.state?.tasks ?? [];

  return (
    <Sheet open={!!taskId} onOpenChange={(o) => { if (!o) onClose(); }} title={t ? t.title : taskId ?? ""}
      header={t && (
        <div className="mt-2 flex flex-wrap items-center gap-2 text-caption text-muted-foreground">
          <span className="font-mono">{t.id}</span>
          <Badge tone={taskTone(t.status)} className="gap-1"><TaskStatusIcon status={t.status} />{sentence(t.status)}</Badge>
          {t.origin && t.origin !== "initial" && <Badge tone="info">{sentence(t.origin)}</Badge>}
          {t.retries > 0 && <span className="inline-flex items-center gap-1"><RotateCcw className="size-3" />{t.retries} {t.retries === 1 ? "retry" : "retries"}</span>}
          {usage && usage.turns > 0 && <span className="tabular-nums">{usage.turns} LLM calls · {Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 }).format(usage.total_tokens)} tok · ${usage.cost_usd.toFixed(4)}</span>}
          {loading && <Loader2 className="size-3.5 animate-spin" aria-label="Loading" />}
        </div>
      )}>
      {!t ? (
        <Empty icon={Activity} title="Task not found" description="It may belong to a different run or project." />
      ) : (
        <div className="flex flex-col">
          <div className="sticky top-0 z-sticky border-b border-border bg-surface-raised px-4 py-2">
            <Segmented value={tab} onValueChange={setTab} items={[
              { value: "details", label: "Details" },
              { value: "activity", label: events.length ? `Activity ${events.length}` : "Activity" },
              { value: "changes", label: "Changes" },
            ]} />
          </div>
          {legacy && (
            <p className="mx-4 mt-3 rounded-md bg-muted px-3 py-2 text-caption text-muted-foreground">
              This server is older than the task view: usage, full history and changes appear after it restarts. Activity below is what this page has seen.
            </p>
          )}
          {tab === "details" && <Details t={t} failedCheck={failedCheck} allTasks={allTasks} onOpenTask={onOpenTask} />}
          {tab === "activity" && (events.length
            ? <ul className="py-2">{events.map((e) => <EventRow key={e.id} e={e} showTask={false} />)}</ul>
            : <Empty icon={Activity} title="No activity yet" description="Agent steps, checks, test runs and commits for this task show up here." />)}
          {tab === "changes" && <Changes detail={detail} legacy={legacy} t={t} />}
        </div>
      )}
    </Sheet>
  );
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[8rem_1fr] gap-3 py-1.5">
      <dt className="text-label text-muted-foreground">{label}</dt>
      <dd className="min-w-0 text-label break-words">{children}</dd>
    </div>
  );
}
const None = () => <span className="text-faint-foreground">None</span>;
const Mono = ({ items }: { items?: string[] }) => items?.length
  ? <ul className="flex flex-col gap-0.5">{items.map((x) => <li key={x} className="font-mono text-caption break-all">{x}</li>)}</ul>
  : <None />;

function Details({ t, failedCheck, allTasks, onOpenTask }: { t: Task; failedCheck?: FactoryEvent; allTasks: Task[]; onOpenTask: (id: string) => void }) {
  return (
    <div className="flex flex-col gap-4 p-4">
      {failedCheck && (
        <div className={cn("flex flex-col gap-1.5 rounded-lg px-3 py-2.5", t.status === "DONE" ? "bg-muted" : "bg-warning/10")} role={t.status === "DONE" ? undefined : "alert"}>
          <div className="flex items-center gap-1.5 text-label font-medium">
            <TriangleAlert className="size-4 text-warning" />
            Last failed check, attempt {(failedCheck.data.attempt ?? 0) + 1}{t.status === "DONE" ? " (fixed since)" : ""}
          </div>
          <pre className="scrollbar-slim m-0 max-h-48 overflow-auto font-mono text-caption/5 break-words whitespace-pre-wrap">{failedCheck.data.excerpt}</pre>
        </div>
      )}
      {!!t.notes?.length && (
        <ul className="flex flex-col gap-1 rounded-lg bg-muted px-3 py-2.5 text-label">
          {t.notes.map((n, i) => <li key={i}>{n}</li>)}
        </ul>
      )}
      {t.description && <p className="text-body whitespace-pre-wrap">{t.description}</p>}
      <dl className="divide-y divide-border border-y border-border">
        <Field label="Kind">{t.kind ? sentence(t.kind) : <None />}</Field>
        <Field label="Commit">
          {t.commit_sha ? (
            <span className="inline-flex items-center gap-1.5 font-mono text-caption">
              <Sha sha={t.commit_sha} len={10} pushed={!!t.pushed} />
              {t.pushed ? <span className="inline-flex items-center gap-1 font-sans text-success"><CloudCheck className="size-3.5" />Pushed</span>
                : <span className="inline-flex items-center gap-1 font-sans text-muted-foreground"><CloudOff className="size-3.5" />Not pushed</span>}
            </span>
          ) : <None />}
        </Field>
        <Field label="Depends on">
          {t.depends_on?.length ? (
            <span className="flex flex-wrap gap-1">
              {t.depends_on.map((d) => {
                const dep = allTasks.find((x) => x.id === d);
                return (
                  <button key={d} type="button" disabled={!dep} onClick={() => onOpenTask(d)} title={dep?.title}
                    className="inline-flex cursor-pointer items-center gap-1 rounded-sm bg-muted px-1.5 font-mono text-caption hover:bg-surface-selected disabled:cursor-default">
                    {dep && <TaskStatusIcon status={dep.status} />}{d}
                  </button>
                );
              })}
            </span>
          ) : <None />}
        </Field>
        <Field label="Target files"><Mono items={t.target_files} /></Field>
        <Field label="Test targets"><Mono items={t.test_targets} /></Field>
        <Field label="Contract tokens">
          {t.contract_tokens?.length ? <span className="flex flex-wrap gap-1">{t.contract_tokens.map((c) => <code key={c} className="rounded-sm bg-muted px-1 font-mono text-caption">{c}</code>)}</span> : <None />}
        </Field>
        <Field label="Acceptance">{t.acceptance_ref?.length ? t.acceptance_ref.join(", ") : <None />}</Field>
        <Field label="Standards">{t.standards_rules?.length ? t.standards_rules.join(", ") : <None />}</Field>
        <Field label="Model">{t.model ? <span className="font-mono text-caption">{t.model}</span> : <None />}</Field>
      </dl>
    </div>
  );
}

function Changes({ detail, legacy, t }: { detail: TaskDetailDto | null; legacy: boolean; t: Task }) {
  if (legacy) return <Empty icon={FileDiff} title="Changes need a server restart" description="The server running now doesn't offer per-task diffs yet." />;
  if (!detail) return <div className="flex items-center gap-2 p-6 text-body text-muted-foreground"><Loader2 className="size-4 animate-spin" />Loading…</div>;
  if (!detail.diff.trim())
    return <Empty icon={FileDiff} title="No changes" description={t.status === "PENDING" ? "This task hasn't started." : t.commit_sha ? "The commit is not in this repository any more." : "Nothing committed for this task."} />;
  const files = diffFiles(detail.diff);
  return (
    <div className="flex flex-col">
      <div className="flex flex-col gap-1 px-4 py-3">
        <span className="text-label font-medium">{detail.diff_kind === "commit" && t.commit_sha ? <>Commit <Sha sha={t.commit_sha} pushed={!!t.pushed} /></> : "Work in progress, not committed yet"}</span>
        <ul className="flex flex-col gap-0.5">
          {files.map((f) => (
            <li key={f.file} className="flex items-center gap-2 font-mono text-caption">
              <span className="min-w-0 flex-1 truncate">{f.file}</span>
              <span className="text-success tabular-nums">+{f.add}</span><span className="text-destructive tabular-nums">−{f.del}</span>
            </li>
          ))}
        </ul>
      </div>
      <DiffView text={detail.diff} className="border-t border-border py-2" />
    </div>
  );
}
