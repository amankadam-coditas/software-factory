import { useState } from "react";
import { Menu } from "@base-ui/react/menu";
import { Check, ChevronsUpDown, FolderGit2, FolderOpen, Loader2, Plus, TriangleAlert, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input, Label } from "@/components/ui/input";
import { Segmented } from "@/components/ui/tabs";
import { FolderBrowser } from "./FolderBrowser";
import { Tip } from "@/components/ui/tooltip";
import type { ProjectsApi } from "@/lib/useProjects";

const item = "relative flex cursor-default items-center gap-2 rounded-menu-item px-2 py-1.5 text-body outline-hidden select-none transition-colors focus:bg-accent focus:text-accent-foreground data-disabled:opacity-50 [&_svg:not([class*='size-'])]:size-4";

export function ProjectSwitcher({ projects }: { projects: ProjectsApi }) {
  const [adding, setAdding] = useState(false);
  const list = projects.data?.projects ?? [];
  const active = list.find((p) => p.active);
  const locked = projects.data?.running;

  return (
    <>
      <Menu.Root>
        <Menu.Trigger className="mx-2 flex h-9 min-w-0 cursor-pointer items-center gap-2 rounded-lg border border-border bg-background px-2 text-left text-body outline-none transition-colors hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50 data-popup-open:bg-muted">
          <FolderGit2 className="size-4 shrink-0 text-muted-foreground" />
          <span className="min-w-0 flex-1 truncate font-medium">{active?.name ?? "Select a project"}</span>
          <ChevronsUpDown className="size-3.5 shrink-0 text-faint-foreground" />
        </Menu.Trigger>
        <Menu.Portal>
          <Menu.Positioner sideOffset={6} align="start" className="z-popover">
            <Menu.Popup className="max-h-(--available-height) w-72 origin-(--transform-origin) overflow-y-auto rounded-menu bg-surface-raised p-1.5 text-popover-foreground shadow-menu ring-1 ring-floating-border outline-none transition-[opacity,scale] duration-150 ease-ui-out data-ending-style:scale-95 data-ending-style:opacity-0 data-ending-style:duration-100 data-ending-style:ease-ui-in data-starting-style:scale-95 data-starting-style:opacity-0 motion-reduce:transition-none">
              <div className="px-2 py-1 text-caption font-medium text-muted-foreground">Projects</div>
              {list.length === 0 && <div className="px-2 py-2 text-body text-muted-foreground">No projects yet.</div>}
              {list.map((p) => (
                <Menu.Item key={p.id} disabled={!p.exists || (!!locked && !p.active)} className={item}
                  onClick={() => { if (!p.active) void projects.select(p.id); }}>
                  <Check className={p.active ? "size-4 shrink-0" : "size-4 shrink-0 opacity-0"} />
                  <div className="min-w-0 flex-1">
                    <div className="truncate">{p.name}</div>
                    <div className="truncate text-caption text-muted-foreground">
                      {!p.exists ? "Folder missing" : [p.branch, p.remote ? "origin" : null].filter(Boolean).join(" · ")}
                    </div>
                  </div>
                  {p.exists && !p.remote && (
                    <Tip label="No git remote: pushes will fail"><TriangleAlert className="size-4 shrink-0 text-warning" /></Tip>
                  )}
                  <Tip label="Remove from list">
                    <span role="button" tabIndex={-1} aria-label={`Remove ${p.name}`} onClick={(e) => { e.stopPropagation(); void projects.remove(p.id); }}
                      className="rounded-sm p-0.5 text-faint-foreground hover:bg-muted hover:text-foreground"><X className="size-3.5" /></span>
                  </Tip>
                </Menu.Item>
              ))}
              {locked && <div className="px-2 py-1 text-caption text-muted-foreground">Switching is paused while a run is active.</div>}
              <Menu.Separator className="-mx-1.5 my-1.5 h-px bg-border" />
              <Menu.Item className={item} onClick={() => { projects.clearError(); setAdding(true); }}><Plus />Add project…</Menu.Item>
            </Menu.Popup>
          </Menu.Positioner>
        </Menu.Portal>
      </Menu.Root>

      <AddProjectDialog open={adding} onOpenChange={setAdding} projects={projects} locked={!!locked} />
    </>
  );
}

function AddProjectDialog({ open, onOpenChange, projects, locked }: { open: boolean; onOpenChange: (o: boolean) => void; projects: ProjectsApi; locked: boolean }) {
  const [mode, setMode] = useState<"local" | "remote">("local");
  const [path, setPath] = useState("");
  const [browsedGit, setBrowsedGit] = useState(false);
  const [url, setUrl] = useState("");
  const [parent, setParent] = useState("");
  const [parentBrowse, setParentBrowse] = useState(false);
  const [busy, setBusy] = useState(false);
  const verb = locked ? "Add" : "Add and switch";

  const done = (ok: boolean) => { if (ok) { onOpenChange(false); setPath(""); setUrl(""); } };
  const submit = async () => {
    setBusy(true);
    done(mode === "local" ? await projects.add(path.trim(), !locked) : await projects.clone(url.trim(), parent.trim(), !locked));
    setBusy(false);
  };
  const ready = mode === "local" ? !!path.trim() : !!url.trim();

  return (
    <Dialog open={open} onOpenChange={(o) => { if (o) projects.clearError(); onOpenChange(o); }} title="Add project"
      description="Pick a local git repo, or clone one from a link. Run state is kept in the repo's .factory folder."
      className="sm:max-w-xl"
      footer={<>
        <Button variant="outline" onClick={() => onOpenChange(false)}>Cancel</Button>
        <Button disabled={busy || !ready} onClick={submit}>{busy && <Loader2 className="animate-spin" />}{mode === "remote" ? (locked ? "Clone" : "Clone and switch") : verb}</Button>
      </>}>
      <div className="flex flex-col gap-4">
        <Segmented value={mode} onValueChange={(v) => { projects.clearError(); setMode(v); }}
          items={[{ value: "local", label: "Local folder" }, { value: "remote", label: "Git link" }]} />
        {mode === "local" ? (
          <div className="flex flex-col gap-2">
            <Label htmlFor="p-path">Repository folder</Label>
            <Input id="p-path" value={path} onChange={(e) => { setPath(e.target.value); setBrowsedGit(false); }} placeholder="Browse below or paste a path"
              aria-invalid={!!projects.error || undefined} onKeyDown={(e) => { if (e.key === "Enter" && path.trim()) void submit(); }} />
            <FolderBrowser onNavigate={(l) => { setPath(l.path); setBrowsedGit(l.is_git); }} onPick={(p) => setPath(p)} />
            <p className="text-caption text-muted-foreground">
              {browsedGit ? "This folder is a git repository." : "Open a folder marked Git repo, or paste a path."}
            </p>
          </div>
        ) : (
          <div className="flex flex-col gap-4">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="p-url">Repository link</Label>
              <Input id="p-url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://github.com/org/repo.git" autoFocus
                aria-invalid={!!projects.error || undefined} onKeyDown={(e) => { if (e.key === "Enter" && url.trim()) void submit(); }} />
              <p className="text-caption text-muted-foreground">https, ssh or git@host:path. Private repos use this machine's git credentials.</p>
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="p-parent">Clone into</Label>
              <div className="flex gap-2">
                <Input id="p-parent" value={parent} onChange={(e) => setParent(e.target.value)} placeholder="Default: ~/forgeline-projects" />
                <Button variant="outline" onClick={() => setParentBrowse((b) => !b)}><FolderOpen />Browse</Button>
              </div>
              {parentBrowse && <FolderBrowser onNavigate={(l) => setParent(l.path)} onPick={(p) => setParent(p)} />}
            </div>
          </div>
        )}
        {projects.error && <p className="text-caption text-destructive" role="alert">{projects.error}</p>}
      </div>
    </Dialog>
  );
}
