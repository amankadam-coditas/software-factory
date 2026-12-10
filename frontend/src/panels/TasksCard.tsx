import { Sha } from "@/lib/remote";
import { CloudCheck, CloudOff, ListChecks, RotateCcw } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Card, CardHeader } from "@/components/ui/card";
import { Empty } from "@/components/ui/empty";
import { Skeleton } from "@/components/ui/skeleton";
import { TaskStatusIcon } from "@/components/ui/task-status";
import { Tip } from "@/components/ui/tooltip";
import { sentence, taskTone } from "@/lib/format";
import type { Task } from "@/lib/types";

export function TasksCard({ tasks, loaded, limit, onOpen }: { tasks?: Task[]; loaded: boolean; limit?: number; onOpen?: (id: string) => void }) {
  const rows = limit ? tasks?.slice(0, limit) : tasks;
  const done = tasks?.filter((t) => t.status === "DONE").length ?? 0;
  return (
    <Card>
      <CardHeader title="Tasks" count={tasks?.length ?? 0}>
        {!!tasks?.length && <span className="text-caption tabular-nums text-muted-foreground">{done} of {tasks.length} done</span>}
      </CardHeader>
      {!loaded ? (
        <div className="flex flex-col gap-2 p-4">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-5 w-full" />)}</div>
      ) : !rows?.length ? (
        <Empty icon={ListChecks} title="No plan yet" description="Tasks appear here once a run has planned its work." />
      ) : (
        <ul className="py-1">
          {rows.map((t) => (
            <li key={t.id} className="flex h-9 min-w-0 items-center gap-2 pr-4 transition-[background-color] duration-150 ease-ui-out hover:bg-surface-hover has-[button:focus-visible]:bg-surface-hover">
              <button type="button" onClick={() => onOpen?.(t.id)} disabled={!onOpen} aria-label={`Open ${t.id}: ${t.title}`}
                className="flex h-full min-w-0 flex-1 cursor-pointer items-center gap-2 pl-4 text-left text-body outline-none focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:ring-inset disabled:cursor-default">
              <span className="w-12 shrink-0 font-mono text-caption tabular-nums text-muted-foreground">{t.id}</span>
              <Tip label={sentence(t.status)}><span className="inline-flex" aria-label={sentence(t.status)}><TaskStatusIcon status={t.status} /></span></Tip>
              <span className="min-w-0 flex-1 truncate" title={t.title}>{t.title}</span>
              {t.origin && t.origin !== "initial" && <Badge tone="info" className="hidden sm:inline-flex">{sentence(t.origin)}</Badge>}
              {t.status !== "PENDING" && t.status !== "DONE" && <Badge tone={taskTone(t.status)} className="hidden md:inline-flex">{sentence(t.status)}</Badge>}
              {t.retries > 0 && (
                <Tip label={`${t.retries} ${t.retries === 1 ? "retry" : "retries"}`}>
                  <span className="inline-flex shrink-0 items-center gap-0.5 text-caption tabular-nums text-muted-foreground"><RotateCcw className="size-3" />{t.retries}</span>
                </Tip>
              )}
              </button>
              <span className="hidden w-[10ch] shrink-0 text-right font-mono text-caption text-muted-foreground sm:inline">
                {t.commit_sha ? <Sha sha={t.commit_sha} pushed={!!t.pushed} /> : <span className="text-faint-foreground">—</span>}
              </span>
              <Tip label={t.pushed ? "Pushed" : "Not pushed"}>
                <span className="inline-flex shrink-0" aria-label={t.pushed ? "Pushed" : "Not pushed"}>
                  {t.pushed ? <CloudCheck className="size-4 text-success" /> : <CloudOff className="size-4 text-faint-foreground" />}
                </span>
              </Tip>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
