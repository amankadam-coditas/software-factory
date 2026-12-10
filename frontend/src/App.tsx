import { useEffect, useState } from "react";
import { useProjects } from "@/lib/useProjects";
import { ProjectSwitcher } from "@/panels/ProjectSwitcher";
import { PreflightCard } from "@/panels/PreflightCard";
import { useControlRoom } from "@/lib/useControlRoom";
import { useTheme } from "@/lib/theme";
import { TooltipProvider } from "@/components/ui/tooltip";
import { Sidebar, VIEWS, type View } from "@/panels/Sidebar";
import { Header } from "@/panels/Header";
import { RunErrorBanner } from "@/panels/RunErrorBanner";
import { EscalationBanner } from "@/panels/EscalationBanner";
import { Overview } from "@/panels/Overview";
import { TasksCard } from "@/panels/TasksCard";
import { ChangeRequestsCard } from "@/panels/ChangeRequestsCard";
import { ArtifactsCard } from "@/panels/ArtifactsCard";
import { LiveLog } from "@/panels/LiveLog";
import { StartRunDialog } from "@/panels/StartRunDialog";
import { TaskDrawer } from "@/panels/TaskDrawer";
import { Segmented } from "@/components/ui/tabs";
import { useRunControls } from "@/panels/RunControls";
import { useAttention } from "@/lib/notify";


export function App() {
  const projects = useProjects();
  const cr = useControlRoom(projects.epoch);
  const activeProject = projects.data?.projects.find((p) => p.active);
  const theme = useTheme();
  const toggleTheme = theme.toggle;
  const ctl = useRunControls(cr);
  const att = useAttention(cr);
  const [view, setView] = useState<View>("overview");
  const [startOpen, setStartOpen] = useState(false);
  const [openTask, setOpenTask] = useState<string | null>(null);
  const st = cr.state;
  const stage = st?.stage || "IDLE";
  const canStart = !!st && !st.running && ["IDLE", "DONE", "FAILED"].includes(stage);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey || e.repeat || startOpen || openTask) return;
      const t = e.target as HTMLElement | null;
      if (t?.closest("input, textarea, select, [contenteditable=true], [role=dialog], [role=menu]")) return;
      if (e.key.toLowerCase() === "t") toggleTheme();
      else if (e.key.toLowerCase() === "n" && canStart) { setStartOpen(true); e.preventDefault(); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [startOpen, openTask, canStart, toggleTheme]);
  const counts = { tasks: st?.tasks?.length ?? 0, changes: st?.change_requests?.length ?? 0, log: cr.events.length };

  return (
    <TooltipProvider>
      <div className="flex h-svh bg-app-shell pt-[env(safe-area-inset-top)]">
        <div className="flex min-w-0 flex-1 flex-col">
          <main className="relative flex min-h-0 min-w-0 flex-1 overflow-hidden bg-page-canvas md:my-2 md:mr-2 md:ml-2 md:rounded-page md:shadow-page md:ring-1 md:ring-page-border">
            <Sidebar view={view} onView={setView} counts={counts} state={st} conn={cr.conn} projects={projects} className="hidden md:flex" />
            <section className="relative flex min-w-0 flex-1 flex-col overflow-hidden">
              <Header cr={cr} ctl={ctl} att={att} dark={theme.dark} onTheme={theme.toggle} canStart={canStart} onStart={() => setStartOpen(true)}
                title={VIEWS.find((v) => v.value === view)!.label} />
              <div className="flex flex-col gap-2 border-b border-border py-2 md:hidden">
                <ProjectSwitcher projects={projects} />
                <div className="overflow-x-auto px-4 [scrollbar-width:none]">
                <Segmented value={view} onValueChange={setView} items={VIEWS.map((v) => ({ value: v.value, label: v.label.split(" ")[0] }))} />
                </div>
              </div>
              <div className="scrollbar-slim min-h-0 flex-1 overflow-y-auto overscroll-contain">
                <div key={view} className="animate-enter-fade mx-auto flex w-full max-w-6xl flex-col gap-4 p-4 md:p-6">
                  <RunErrorBanner stage={stage} error={st?.running ? null : st?.error} />
                  <EscalationBanner esc={cr.esc} onAnswer={cr.answer} />
                  {view === "overview" && <Overview cr={cr} ctl={ctl} onView={setView} onOpenTask={setOpenTask} />}
                  {view === "tasks" && <TasksCard tasks={st?.tasks} loaded={cr.loaded} onOpen={setOpenTask} />}
                  {view === "changes" && <ChangeRequestsCard crs={st?.change_requests ?? []} tasks={st?.tasks} events={cr.events} onOpenTask={setOpenTask} />}
                  {view === "artifacts" && <ArtifactsCard />}
                  {view === "preflight" && <PreflightCard project={activeProject} />}
                  {view === "log" && <LiveLog events={cr.events} tasks={st?.tasks} onOpenTask={setOpenTask} />}
                </div>
              </div>
            </section>
          </main>
        </div>
      </div>
      <TaskDrawer taskId={openTask} onClose={() => setOpenTask(null)} onOpenTask={setOpenTask} cr={cr} />
      <StartRunDialog open={startOpen} onOpenChange={setStartOpen} onStarted={() => { void cr.reload(); void projects.refresh(); }} boundRepo={activeProject?.path ?? null} project={activeProject} darkDefault={st?.defaults?.dark} />
    </TooltipProvider>
  );
}
