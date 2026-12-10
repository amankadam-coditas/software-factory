import { useCallback, useEffect, useRef, useState } from "react";
import { CheckCircle2, FileUp, Loader2, RotateCw, TriangleAlert, XCircle } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input, Label, Textarea } from "@/components/ui/input";
import { runPreflight, startRun } from "@/lib/api";
import { cn } from "@/lib/cn";
import type { PreflightDto, Project } from "@/lib/types";

/** Preflight results are reused for a while: model probes take seconds and rarely change. */
const PREFLIGHT_TTL_MS = 10 * 60 * 1000;
const preflightCache = new Map<string, { at: number; res: PreflightDto }>();
const draftKey = (p?: Project) => `forgeline.draft.${p?.id ?? "none"}`;

function usePreflight(open: boolean, project?: Project) {
  const [res, setRes] = useState<PreflightDto | null>(null);
  const [at, setAt] = useState(0);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const run = useCallback(async (force = false) => {
    if (!project) return;
    const hit = preflightCache.get(project.id);
    if (!force && hit && Date.now() - hit.at < PREFLIGHT_TTL_MS) { setRes(hit.res); setAt(hit.at); setErr(""); return; }
    setBusy(true); setErr(""); setRes(null);
    try {
      const r = await runPreflight(project.id);
      preflightCache.set(project.id, { at: Date.now(), res: r });
      setRes(r); setAt(Date.now());
    } catch (e) { setErr((e as Error).message); }
    setBusy(false);
  }, [project]);
  useEffect(() => { if (open && project?.exists) void run(); }, [open, project, run]);
  return { res, at, busy, err, run };
}

function PreflightSummary({ pf }: { pf: ReturnType<typeof usePreflight> }) {
  if (pf.busy) return (
    <div className="flex items-center gap-2 rounded-lg bg-muted/60 px-3 py-2.5 text-label text-muted-foreground" role="status">
      <Loader2 className="size-4 shrink-0 animate-spin" />Running preflight checks: models, push access, freeze time, budgets…
    </div>
  );
  if (pf.err) return (
    <div className="flex items-center gap-2 rounded-lg bg-warning/10 px-3 py-2.5 text-label" role="alert">
      <TriangleAlert className="size-4 shrink-0 text-warning" /><span className="min-w-0 flex-1">Preflight could not run: {pf.err}</span>
      <Button size="xs" variant="ghost" onClick={() => void pf.run(true)}><RotateCw />Retry</Button>
    </div>
  );
  if (!pf.res) return null;
  const failed = pf.res.checks.filter((c) => !c.ok);
  const mins = Math.round((Date.now() - pf.at) / 60000);
  const age = mins < 1 ? "just now" : `${mins}m ago`;
  return (
    <div className={cn("flex flex-col gap-1.5 rounded-lg px-3 py-2.5 text-label", failed.length ? "bg-destructive/8" : "bg-success/8")} role="status">
      <div className="flex items-center gap-2">
        {failed.length ? <XCircle className="size-4 shrink-0 text-destructive" /> : <CheckCircle2 className="size-4 shrink-0 text-success" />}
        <span className="min-w-0 flex-1 font-medium">
          {failed.length ? `${failed.length} of ${pf.res.checks.length} preflight checks failed` : `All ${pf.res.checks.length} preflight checks passed`}
          <span className="font-normal text-muted-foreground"> · {age}</span>
        </span>
        <Button size="xs" variant="ghost" onClick={() => void pf.run(true)}><RotateCw />Re-run</Button>
      </div>
      {failed.length > 0 && (
        <ul className="flex flex-col gap-1 pl-6">
          {failed.map((c) => (
            <li key={c.name}><span className="font-medium capitalize">{c.name}</span>{c.detail && <span className="text-muted-foreground">: {c.detail}</span>}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function StartRunDialog({ open, onOpenChange, onStarted, boundRepo, project, darkDefault }: {
  open: boolean; onOpenChange: (o: boolean) => void; onStarted: () => void; boundRepo?: string | null; project?: Project; darkDefault?: boolean;
}) {
  const [repo, setRepo] = useState("");
  const [feature, setFeature] = useState("");
  const [dark, setDark] = useState(!!darkDefault);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const file = useRef<HTMLInputElement>(null);
  const pf = usePreflight(open, project);
  const noRemote = !!project && project.exists && !project.remote;
  const failed = !!pf.res && !pf.res.ok;

  // Restore the unsent draft for this project, and the server's escalation default.
  useEffect(() => {
    if (!open) return;
    setFeature(localStorage.getItem(draftKey(project)) ?? "");
    setDark(!!darkDefault); setErr("");
  }, [open, project, darkDefault]);
  const edit = (v: string) => { setFeature(v); localStorage.setItem(draftKey(project), v); };

  const loadFile = async (f?: File) => {
    if (!f) return;
    if (f.size > 200_000) { setErr("That file is over 200 KB. Paste the relevant part instead."); return; }
    edit(await f.text()); setErr("");
  };

  const canGo = !busy && !!feature.trim() && !noRemote;     // a slow preflight never blocks a start
  const go = async () => {
    if (!canGo) return;
    setBusy(true); setErr("");
    try {
      await startRun(feature.trim(), boundRepo ? null : repo.trim() || null, dark);
      localStorage.removeItem(draftKey(project));
      onOpenChange(false); setFeature(""); onStarted();
    } catch (e) { setErr((e as Error).message); }
    setBusy(false);
  };
  const words = feature.trim() ? feature.trim().split(/\s+/).length : 0;

  return (
    <Dialog open={open} onOpenChange={onOpenChange} title="Start a run" className="sm:max-w-xl"
      description="Describe the feature. Include endpoint paths, function names and status codes so they can be checked."
      footer={<>
        <span className="mr-auto self-center text-caption text-muted-foreground">Ctrl + Enter to start</span>
        <Button variant="outline" onClick={() => onOpenChange(false)}>Cancel</Button>
        <Button disabled={!canGo} onClick={go} variant={failed ? "destructive" : "default"}>
          {busy && <Loader2 className="animate-spin" />}{failed ? "Start anyway" : "Start run"}
        </Button>
      </>}>
      <div className="flex flex-col gap-4">
        {noRemote ? (
          <div className="flex items-start gap-2 rounded-lg bg-warning/10 px-3 py-2.5 text-label" role="alert">
            <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warning" />
            <div className="min-w-0">
              <div className="font-medium">{project!.name} has no git remote</div>
              <p className="text-muted-foreground">ForgeLine pushes every green commit, so the run would stop at the push check. Add one, then reopen this dialog:</p>
              <code className="mt-1.5 block rounded-md bg-muted px-2 py-1 font-mono text-caption break-all">git remote add origin &lt;url&gt;</code>
            </div>
          </div>
        ) : <PreflightSummary pf={pf} />}
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="s-repo">Repository path</Label>
          <Input id="s-repo" value={boundRepo ?? repo} readOnly={!!boundRepo} onChange={(e) => setRepo(e.target.value)}
            placeholder="Path to a local git repo" className={boundRepo ? "font-mono text-caption" : undefined} />
          <p className="text-caption text-muted-foreground">
            {boundRepo ? "The active project. Switch projects from the menu at the top of the sidebar." : "Path to a local git repo."}
          </p>
        </div>
        <div className="flex flex-col gap-1.5">
          <div className="flex items-center gap-2">
            <Label htmlFor="s-feature">Feature request</Label>
            <Button size="xs" variant="ghost" className="ml-auto" onClick={() => file.current?.click()}><FileUp />Load from file</Button>
            <input ref={file} type="file" accept=".md,.txt,.markdown,text/plain,text/markdown" className="hidden"
              onChange={(e) => { void loadFile(e.target.files?.[0]); e.target.value = ""; }} />
          </div>
          <Textarea id="s-feature" value={feature} onChange={(e) => edit(e.target.value)} className="min-h-40 font-mono text-label" aria-invalid={!!err || undefined}
            onKeyDown={(e) => { if ((e.metaKey || e.ctrlKey) && e.key === "Enter") { e.preventDefault(); void go(); } }}
            placeholder={"Add a GET /api/reports/{id}/export endpoint that returns CSV.\n404 when the report does not exist…"} />
          <div className="flex items-center gap-2 text-caption text-muted-foreground">
            <span className="tabular-nums">{words} {words === 1 ? "word" : "words"}</span>
            {feature && <span>· Draft saved</span>}
            {err && <span className="ml-auto text-destructive" role="alert">{err}</span>}
          </div>
        </div>
        <label className="flex cursor-pointer items-start gap-2.5 text-body">
          <input type="checkbox" checked={!dark} onChange={(e) => setDark(!e.target.checked)} className="mt-0.5 size-4 shrink-0 accent-brand" />
          <span className="flex flex-col gap-0.5">
            <span className="font-medium">Ask me when the factory is blocked</span>
            <span className="text-label text-muted-foreground">Escalations wait for your answer, then apply the proposed default when they time out. Off: defaults apply at once (dark factory).</span>
          </span>
        </label>
      </div>
    </Dialog>
  );
}
