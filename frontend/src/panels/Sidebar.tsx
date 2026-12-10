import { Activity, FileText, GitPullRequestArrow, History, LayoutDashboard, ListChecks, ShieldCheck } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/cn";
import { phaseTone, sentence, stageTone } from "@/lib/format";
import type { Conn } from "@/lib/useControlRoom";
import type { RunStateDto } from "@/lib/types";
import type { ProjectsApi } from "@/lib/useProjects";
import { ProjectSwitcher } from "./ProjectSwitcher";
import { harnessDetail, harnessText } from "./HarnessChip";
import { Tip } from "@/components/ui/tooltip";
import { Kbd } from "@/components/ui/kbd";

export type View = "overview" | "tasks" | "changes" | "artifacts" | "log" | "preflight" | "history";

export const VIEWS: { value: View; label: string; icon: typeof Activity }[] = [
  { value: "overview", label: "Overview", icon: LayoutDashboard },
  { value: "tasks", label: "Tasks", icon: ListChecks },
  { value: "changes", label: "Change requests", icon: GitPullRequestArrow },
  { value: "artifacts", label: "Artifacts", icon: FileText },
  { value: "preflight", label: "Preflight", icon: ShieldCheck },
  { value: "log", label: "Live log", icon: Activity },
  { value: "history", label: "Run history", icon: History },
];

/** A sidebar badge means "look here": something failed, waits on the operator, or is new. */
export type NavBadge = { n?: number; tone: "bad" | "warn" | "info"; label: string };
const BADGE = { bad: "bg-destructive text-white", warn: "bg-warning text-white", info: "bg-brand/15 text-brand" } as const;

export function Sidebar({ view, onView, badges, state, conn, projects, className }: {
  view: View; onView: (v: View) => void; badges: Partial<Record<View, NavBadge>>;
  state: RunStateDto | null; conn: Conn; projects: ProjectsApi; className?: string;
}) {
  const stage = state?.stage || "IDLE";
  const phase = state?.deadline?.phase || "NORMAL";
  return (
    <aside className={cn("w-[240px] shrink-0 flex-col border-r bg-page-canvas", className)}>
      <div className="flex h-12 shrink-0 items-center gap-2 pr-2.5 pl-5">
        <div className="flex size-6 items-center justify-center rounded-md bg-primary text-micro font-semibold text-primary-foreground">F</div>
        <span className="truncate text-title-sm font-semibold">ForgeLine</span>
      </div>
      <div className="pb-1"><ProjectSwitcher projects={projects} /></div>
      <nav className="scrollbar-slim min-h-0 flex-1 overflow-y-auto px-2 pb-4" aria-label="Views">
        <div className="mt-2 flex h-7 items-center px-3 text-caption font-medium text-muted-foreground">Control room</div>
        {VIEWS.map(({ value, label, icon: Icon }, i) => {
          const b = badges[value];
          return (
          <button key={value} type="button" data-active={view === value} aria-current={view === value ? "page" : undefined}
            onClick={() => onView(value)} aria-keyshortcuts={String(i + 1)} title={`${label} (${i + 1})`}
            className="group flex min-h-8 w-full cursor-pointer items-center gap-2.5 rounded-nav-item px-3 py-1.5 text-left text-body text-muted-foreground outline-none transition-colors hover:bg-surface-hover hover:text-foreground focus-visible:outline-2 focus-visible:outline-solid focus-visible:outline-ring data-[active=true]:bg-surface-selected data-[active=true]:text-surface-selected-foreground">
            <Icon className="size-4 shrink-0" />
            <span className="truncate">{label}</span>
            {b ? (
              <Tip label={b.label}>
                <span className={cn("ml-auto inline-flex h-4 min-w-4 items-center justify-center rounded-full px-1 text-micro font-semibold tabular-nums", BADGE[b.tone])}
                  aria-label={b.label}>{b.n ?? "!"}</span>
              </Tip>
            ) : <Kbd className="ml-auto opacity-0 transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100">{i + 1}</Kbd>}
          </button>
          );
        })}
      </nav>
      <div className="flex flex-col gap-2 border-t border-border p-3 text-label">
        <div className="flex items-center justify-between"><span className="text-muted-foreground">Stage</span><Badge tone={stageTone(stage)} dot>{sentence(stage)}</Badge></div>
        <div className="flex items-center justify-between"><span className="text-muted-foreground">Deadline</span><Badge tone={phaseTone(phase)} dot>{sentence(phase)}</Badge></div>
        <div className="flex items-center justify-between"><span className="text-muted-foreground">Stream</span>
          <Badge tone={conn === "live" ? "ok" : conn === "reconnecting" ? "warn" : "bad"} dot>{sentence(conn)}</Badge></div>
        <div className="flex items-center justify-between gap-2"><span className="text-muted-foreground">Harness</span>
          <Tip label={harnessDetail(state?.harness)}>
            <span tabIndex={0} className="min-w-0 truncate rounded-sm font-mono text-caption text-foreground outline-none focus-visible:outline-2 focus-visible:outline-solid focus-visible:outline-ring">{harnessText(state?.harness)}</span>
          </Tip></div>
      </div>
    </aside>
  );
}
