import { useState } from "react";
import { Menu } from "@base-ui/react/menu";
import { Check, CheckCircle2, ChevronsUpDown, FolderGit2, FolderOpen, Loader2, Plus, ShieldAlert, TriangleAlert, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input, Label } from "@/components/ui/input";
import { Segmented } from "@/components/ui/tabs";
import { pickFolder, validateProject } from "@/lib/api";
import type { Validation } from "@/lib/types";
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
        <Menu.Trigger className="mx-2 flex h-9 w-[calc(100%-1rem)] min-w-0 cursor-pointer items-center gap-2 rounded-lg border border-border bg-background px-2 text-left text-body outline-none transition-colors hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50 data-popup-open:bg-muted">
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
  const [check, setCheck] = useState<Validation | null>(null);   // result for `path`; null = not checked yet
  const [picking, setPicking] = useState(false);
  const [note, setNote] = useState("");
  const [url, setUrl] = useState("");
  const [parent, setParent] = useState("");
  const [busy, setBusy] = useState(false);

  const reset = () => { setPath(""); setUrl(""); setCheck(null); setNote(""); };
  const verdict = async (p: string) => { try { setCheck(await validateProject(p)); } catch (e) { setCheck({ valid: false, reason: (e as Error).message, path: p }); } };

  // Opens the OS folder dialog; once a folder is chosen it is checked and the result shown.
  const choose = async (kind: "repo" | "folder") => {
    setPicking(true); setNote(""); projects.clearError();
    try {
      const r = await pickFolder(kind);
      if (r.cancelled || !r.path) { setNote("No folder selected."); }
      else if (kind === "repo") { setPath(r.path); setCheck(r.validation); }
      else setParent(r.path);
    } catch (e) { setNote((e as Error).message); }
    setPicking(false);
  };

  const submit = async () => {
    setBusy(true);
    let ok = false;
    if (mode === "local") {
      const v = check ?? (await validateProject(path.trim()));
      setCheck(v);
      ok = v.valid && (await projects.add(v.path, !locked));
    } else ok = await projects.clone(url.trim(), parent.trim(), !locked);
    setBusy(false);
    if (ok) { onOpenChange(false); reset(); }
  };
  const ready = mode === "local" ? !!path.trim() && check?.valid !== false : !!url.trim();

  return (
    <Dialog open={open} onOpenChange={(o) => { if (o) { projects.clearError(); setNote(""); } onOpenChange(o); }} title="Add project"
      description="Pick a local git repo, or clone one from a link. Run state is kept in the repo's .factory folder."
      className="sm:max-w-lg"
      footer={<>
        <Button variant="outline" onClick={() => onOpenChange(false)}>Cancel</Button>
        <Button disabled={busy || picking || !ready} onClick={submit}>{busy && <Loader2 className="animate-spin" />}{mode === "remote" ? (locked ? "Clone" : "Clone and switch") : locked ? "Add" : "Add and switch"}</Button>
      </>}>
      <div className="flex flex-col gap-4">
        <Segmented value={mode} onValueChange={(v) => { projects.clearError(); setNote(""); setMode(v); }}
          items={[{ value: "local", label: "Local folder" }, { value: "remote", label: "Git link" }]} />
        {mode === "local" ? (
          <div className="flex flex-col gap-2">
            <Label htmlFor="p-path">Repository folder</Label>
            <div className="flex gap-2">
              <Input id="p-path" value={path} onChange={(e) => { setPath(e.target.value); setCheck(null); setNote(""); }}
                onBlur={() => { if (path.trim() && !check) void verdict(path.trim()); }}
                placeholder="Choose a folder, or paste a path" aria-invalid={check?.valid === false || undefined}
                onKeyDown={(e) => { if (e.key === "Enter" && path.trim()) void submit(); }} />
              <Button variant="outline" disabled={picking} onClick={() => void choose("repo")}>
                {picking ? <Loader2 className="animate-spin" /> : <FolderOpen />}{picking ? "Waiting…" : "Choose…"}
              </Button>
            </div>
            {picking && <p className="text-caption text-muted-foreground" role="status">The folder dialog is open on this computer. It may be behind this window.</p>}
            {check?.valid && <p className="flex items-center gap-1.5 text-label text-success" role="status"><CheckCircle2 className="size-4" />Git repository. Ready to add.</p>}
            {check && !check.valid && (
              <p className="flex items-start gap-1.5 rounded-lg bg-destructive/8 px-2.5 py-2 text-label text-destructive" role="alert">
                <ShieldAlert className="mt-0.5 size-4 shrink-0" /><span>{check.reason} Choose a different folder.</span>
              </p>
            )}
            {note && !picking && <p className="text-caption text-muted-foreground" role="status">{note}</p>}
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
                <Button variant="outline" disabled={picking} onClick={() => void choose("folder")}>
                  {picking ? <Loader2 className="animate-spin" /> : <FolderOpen />}Choose…
                </Button>
              </div>
              {note && !picking && <p className="text-caption text-muted-foreground" role="status">{note}</p>}
            </div>
          </div>
        )}
        {projects.error && <p className="text-caption text-destructive" role="alert">{projects.error}</p>}
      </div>
    </Dialog>
  );
}
