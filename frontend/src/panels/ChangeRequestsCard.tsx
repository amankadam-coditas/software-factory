import { useMemo, useRef, useState } from "react";
import { Check, ChevronRight, CircleAlert, FileUp, GitPullRequestArrow } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Empty } from "@/components/ui/empty";
import { Textarea } from "@/components/ui/input";
import { TaskStatusIcon } from "@/components/ui/task-status";
import { cn } from "@/lib/cn";
import type { FactoryEvent } from "@/lib/events";
import { sentence } from "@/lib/format";
import { sendChangeRequest } from "@/lib/api";
import { FILE_ACCEPT, fileText } from "@/lib/fileText";
import type { ChangeRequest, Task, Tone } from "@/lib/types";
import { EventRow } from "./EventList";

const FINAL = new Set(["DONE", "CANCELLED", "SKIPPED", "FAILED"]);
const CHANNEL: Record<string, string> = { http: "Control room", inbox: "Inbox folder", poller: "Remote poller", github: "GitHub issue" };
const STEPS = ["Received", "Planned", "Built", "Absorbed"] as const;

type Life = { step: number; failed: boolean; label: string; tone: Tone; hint?: string };

/** Where a change request is: received → planned (delta tasks) → built → absorbed, or failed.
 *  Before planning, the latest event says why it waits (current task, deadline phase). */
export function lifecycle(c: ChangeRequest, tasks: Task[], events: FactoryEvent[]): Life {
  if (c.failed) return { step: c.planned ? 1 : 0, failed: true, label: "Failed", tone: "bad", hint: c.error ?? undefined };
  if (c.absorbed) return { step: 3, failed: false, label: "Absorbed", tone: "ok" };
  if (c.planned) {
    const mine = tasks.filter((t) => c.task_ids?.includes(t.id));
    const done = mine.filter((t) => FINAL.has(t.status)).length;
    if (mine.length && done === mine.length) return { step: 2, failed: false, label: "Built", tone: "info", hint: "Waiting for QA and the gate" };
    return { step: 1, failed: false, label: mine.length ? `Building ${done}/${mine.length}` : "Planned", tone: "info" };
  }
  const last = [...events].reverse().find((e) => e.data.cr === c.id && ["cr_waiting", "cr_deferred", "cr_planning", "task_interrupted"].includes(e.type));
  if (last?.type === "cr_planning") return { step: 0, failed: false, label: "Planning", tone: "info" };
  if (last?.type === "cr_deferred") return { step: 0, failed: false, label: "Deferred", tone: "warn", hint: last.title };
  if (last?.type === "cr_waiting") return { step: 0, failed: false, label: "Queued", tone: "neutral", hint: `Waits for ${last.data.task ?? "the current task"} to finish` };
  if (last?.type === "task_interrupted") return { step: 0, failed: false, label: "Queued", tone: "neutral", hint: `Interrupted ${last.data.task} to plan this first` };
  return { step: 0, failed: false, label: "Received", tone: "neutral" };
}

const when = (ts?: string | null) => (ts ? new Date(ts).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false }) : "");

function Stepper({ life }: { life: Life }) {
  return (
    <ol className="flex flex-wrap items-center gap-1" aria-label="Lifecycle">
      {STEPS.map((s, i) => {
        const failedHere = life.failed && i === life.step + 1;
        const state = i <= life.step ? "done" : failedHere ? "failed" : i === life.step + 1 && !life.failed ? "next" : "todo";
        return (
          <li key={s} className="flex items-center gap-1">
            <span className={cn("inline-flex h-6 items-center gap-1 rounded-md px-1.5 text-caption",
              state === "done" && "text-foreground", state === "next" && "bg-brand/10 font-medium text-brand",
              state === "failed" && "bg-destructive/10 font-medium text-destructive", state === "todo" && "text-faint-foreground")}>
              {state === "done" ? <Check className="size-3 text-success" /> : state === "failed" ? <CircleAlert className="size-3" /> : <span className="size-1.5 rounded-full bg-current" />}
              {failedHere ? "Failed" : s}
            </span>
            {i < STEPS.length - 1 && <ChevronRight className="size-3 text-faint-foreground" aria-hidden />}
          </li>
        );
      })}
    </ol>
  );
}

function Detail({ c, life, tasks, events, onOpenTask }: { c: ChangeRequest; life: Life; tasks: Task[]; events: FactoryEvent[]; onOpenTask: (id: string) => void }) {
  const mine = tasks.filter((t) => c.task_ids?.includes(t.id) || t.origin === c.id);
  const cancelled = c.cancelled_task_ids ?? [];
  const history = events.filter((e) => e.data.cr === c.id || (e.type === "delta_plan_ready" && e.data.origin === c.id));
  return (
    <div className="flex flex-col gap-3 border-t border-border bg-surface-hover/40 px-4 py-3">
      <Stepper life={life} />
      {life.hint && <p className={cn("text-label", life.failed ? "text-destructive" : "text-muted-foreground")}>{life.hint}</p>}
      <p className="text-body whitespace-pre-wrap break-words">{c.text}</p>
      <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-label">
        <dt className="text-muted-foreground">From</dt>
        <dd>{CHANNEL[c.channel ?? ""] ?? c.channel ?? "Unknown"}{c.operator_relayed ? " · relayed by the operator" : ""}</dd>
        {c.received_at && <><dt className="text-muted-foreground">Received</dt><dd className="tabular-nums">{when(c.received_at)}</dd></>}
        {c.absorbed_at && <><dt className="text-muted-foreground">Absorbed</dt><dd className="tabular-nums">{when(c.absorbed_at)}</dd></>}
        {cancelled.length > 0 && <><dt className="text-muted-foreground">Cancelled</dt>
          <dd className="flex flex-wrap gap-1">{cancelled.map((id) => (
            <button key={id} type="button" onClick={() => onOpenTask(id)} className="cursor-pointer rounded font-mono text-caption text-muted-foreground line-through outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring/50">{id}</button>
          ))}</dd></>}
      </dl>
      {mine.length > 0 && (
        <div className="flex flex-col">
          <span className="pb-1 text-caption font-medium text-muted-foreground">Tasks</span>
          <ul className="-mx-2">
            {mine.map((t) => (
              <li key={t.id}>
                <button type="button" onClick={() => onOpenTask(t.id)}
                  className="flex h-8 w-full min-w-0 cursor-pointer items-center gap-2 rounded-md px-2 text-left text-body outline-none hover:bg-surface-hover focus-visible:ring-2 focus-visible:ring-ring/50">
                  <span className="w-12 shrink-0 font-mono text-caption text-muted-foreground">{t.id}</span>
                  <TaskStatusIcon status={t.status} />
                  <span className="min-w-0 flex-1 truncate">{t.title}</span>
                  <span className="shrink-0 text-caption text-muted-foreground">{sentence(t.status)}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
      {history.length > 0 && (
        <div className="flex flex-col">
          <span className="pb-1 text-caption font-medium text-muted-foreground">History</span>
          <ul className="-mx-4">{history.map((e) => <EventRow key={e.id} e={e} onTask={onOpenTask} />)}</ul>
        </div>
      )}
    </div>
  );
}

export function ChangeRequestsCard({ crs, tasks = [], events = [], onOpenTask }: { crs: ChangeRequest[]; tasks?: Task[]; events?: FactoryEvent[]; onOpenTask: (id: string) => void }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; t: string } | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const submit = async () => {
    setBusy(true);
    try {
      const r: ChangeRequest = await (await sendChangeRequest(text.trim())).json();
      setText(""); setOpen(r.id);
      setMsg({ ok: true, t: crs.some((c) => c.id === r.id) ? `Same as ${r.id}, which is already queued.` : `Submitted as ${r.id}.` });
    } catch (e) { setMsg({ ok: false, t: "Failed: " + (e as Error).message }); }
    setBusy(false);
  };
  const file = useRef<HTMLInputElement>(null);
  const loadFile = async (f?: File) => {
    if (!f) return;
    try { setText(await fileText(f)); setMsg({ ok: true, t: `Loaded ${f.name}; check it, then submit.` }); }
    catch (e) { setMsg({ ok: false, t: (e as Error).message }); }
  };
  const rows = useMemo(() => crs.slice().reverse().map((c) => ({ c, life: lifecycle(c, tasks, events) })), [crs, tasks, events]);
  const active = rows.filter((r) => !r.c.absorbed && !r.c.failed).length;
  return (
    <Card>
      <CardHeader title="Change requests" count={crs.length}>
        {active > 0 && <Badge tone="info">{active} in progress</Badge>}
      </CardHeader>
      <CardContent className="flex flex-col gap-2">
        <Textarea value={text} onChange={(e) => setText(e.target.value)} placeholder="Describe the change" aria-label="Change request"
          onKeyDown={(e) => { if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && text.trim()) void submit(); }} />
        <div className="flex items-center gap-2">
          <Button disabled={busy || !text.trim()} onClick={submit}>Submit</Button>
          <span className="text-caption text-muted-foreground">Ctrl + Enter to submit</span>
          <Button size="xs" variant="ghost" onClick={() => file.current?.click()}><FileUp />Load from file</Button>
          <input ref={file} type="file" accept={FILE_ACCEPT} className="hidden" aria-label="Load a change request from a file"
            onChange={(e) => { void loadFile(e.target.files?.[0]); e.target.value = ""; }} />
          {msg && <span role="status" className={msg.ok ? "ml-auto text-label text-muted-foreground" : "ml-auto text-label text-destructive"}>{msg.t}</span>}
        </div>
      </CardContent>
      {rows.length === 0 ? (
        <div className="flex border-t border-border"><Empty icon={GitPullRequestArrow} title="No change requests" description="Submitted requests are planned as delta tasks and absorbed into the run." /></div>
      ) : (
        <ul className="border-t border-border">
          {rows.map(({ c, life }) => {
            const expanded = open === c.id;
            return (
              <li key={c.id} className="border-b border-border last:border-b-0">
                <button type="button" onClick={() => setOpen(expanded ? null : c.id)} aria-expanded={expanded}
                  className="flex min-h-9 w-full cursor-pointer items-center gap-3 px-4 py-1.5 text-left outline-none transition-colors duration-150 ease-ui-out hover:bg-surface-hover focus-visible:bg-surface-hover focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:ring-inset">
                  <ChevronRight className={cn("size-3.5 shrink-0 text-faint-foreground transition-transform duration-150", expanded && "rotate-90")} />
                  <span className="font-mono text-caption tabular-nums text-muted-foreground">{c.id}</span>
                  <span className="min-w-0 flex-1 truncate text-body" title={c.text}>{c.text}</span>
                  {!!c.task_ids?.length && <span className="hidden shrink-0 font-mono text-caption text-muted-foreground sm:inline">{c.task_ids.join(", ")}</span>}
                  <Badge tone={life.tone}>{life.label}</Badge>
                </button>
                {expanded && <Detail c={c} life={life} tasks={tasks} events={events} onOpenTask={onOpenTask} />}
              </li>
            );
          })}
        </ul>
      )}
    </Card>
  );
}
