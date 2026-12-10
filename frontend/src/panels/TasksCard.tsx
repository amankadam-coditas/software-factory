import { ListChecks } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Card, CardHeader } from "@/components/ui/card";
import { Empty } from "@/components/ui/empty";
import { Skeleton } from "@/components/ui/skeleton";
import { TaskStatusIcon } from "@/components/ui/task-status";
import { sentence, taskTone } from "@/lib/format";
import type { Task } from "@/lib/types";

const th = "h-8 px-4 text-left text-label font-medium whitespace-nowrap text-muted-foreground";
const td = "h-9 px-4 text-body whitespace-nowrap";

export function TasksCard({ tasks, loaded, limit }: { tasks?: Task[]; loaded: boolean; limit?: number }) {
  const rows = limit ? tasks?.slice(0, limit) : tasks;
  return (
    <Card>
      <CardHeader title="Tasks" count={tasks?.length ?? 0} />
      {!loaded ? (
        <div className="flex flex-col gap-2 p-4">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-5 w-full" />)}</div>
      ) : !rows?.length ? (
        <Empty icon={ListChecks} title="No plan yet" description="Tasks appear here once a run has planned its work." />
      ) : (
        <div className="scrollbar-slim overflow-x-auto">
          <table className="w-full border-collapse">
            <thead><tr className="border-b border-border">
              <th className={th}>Task</th><th className={th}>Title</th><th className={th}>Origin</th>
              <th className={th}>Status</th><th className={`${th} text-right`}>Retries</th><th className={th}>Commit</th><th className={th}>Pushed</th>
            </tr></thead>
            <tbody>
              {rows.map((t) => (
                <tr key={t.id} className="border-b border-border/60 transition-colors duration-150 ease-ui-out last:border-0 hover:bg-surface-hover">
                  <td className={`${td} font-mono text-caption tabular-nums text-muted-foreground`}>{t.id}</td>
                  <td className={`${td} max-w-xs truncate whitespace-normal`} title={t.title}>{t.title}</td>
                  <td className={`${td} text-muted-foreground`}>{t.origin || "initial"}</td>
                  <td className={td}><span className="inline-flex items-center gap-1"><TaskStatusIcon status={t.status} /><Badge tone={taskTone(t.status)} className="-ml-1.5">{sentence(t.status)}</Badge></span></td>
                  <td className={`${td} text-right tabular-nums`}>{t.retries}</td>
                  <td className={`${td} font-mono text-caption text-muted-foreground`}>{t.commit_sha ? t.commit_sha.slice(0, 8) : <span className="text-faint-foreground">—</span>}</td>
                  <td className={`${td} text-muted-foreground`}>{t.pushed ? "Yes" : "No"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
