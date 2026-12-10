import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input, Label, Textarea } from "@/components/ui/input";
import { startRun } from "@/lib/api";
import type { Project } from "@/lib/types";
import { TriangleAlert } from "lucide-react";

export function StartRunDialog({ open, onOpenChange, onStarted, boundRepo, project }: { open: boolean; onOpenChange: (o: boolean) => void; onStarted: () => void; boundRepo?: string | null; project?: Project }) {
  const [repo, setRepo] = useState("");
  const [feature, setFeature] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const noRemote = !!project && project.exists && !project.remote;
  const go = async () => {
    setBusy(true); setErr("");
    try { await startRun(feature.trim(), boundRepo ? null : repo.trim() || null); onOpenChange(false); setFeature(""); onStarted(); }
    catch (e) { setErr((e as Error).message); }
    setBusy(false);
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange} title="Start a run" description="Describe the feature. Include endpoint paths, function names and status codes so they can be checked."
      footer={<>
        <Button variant="outline" onClick={() => onOpenChange(false)}>Cancel</Button>
        <Button disabled={busy || !feature.trim() || noRemote} onClick={go}>Start run</Button>
      </>}>
      <div className="flex flex-col gap-4">
        {noRemote && (
          <div className="flex items-start gap-2 rounded-lg bg-warning/10 px-3 py-2.5 text-label" role="alert">
            <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warning" />
            <div className="min-w-0">
              <div className="font-medium">{project!.name} has no git remote</div>
              <p className="text-muted-foreground">ForgeLine pushes every green commit, so the run would stop at the push check. Add one, then reopen this dialog:</p>
              <code className="mt-1.5 block rounded-md bg-muted px-2 py-1 font-mono text-caption break-all">git remote add origin &lt;url&gt;</code>
            </div>
          </div>
        )}
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="s-repo">Repository path</Label>
          <Input id="s-repo" value={boundRepo ?? repo} readOnly={!!boundRepo} onChange={(e) => setRepo(e.target.value)}
            placeholder="Path to a local git repo" className={boundRepo ? "font-mono text-caption" : undefined} />
          <p className="text-caption text-muted-foreground">
            {boundRepo ? "The active project. Switch projects from the menu at the top of the sidebar." : "Path to a local git repo."}
          </p>
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="s-feature">Feature request</Label>
          <Textarea id="s-feature" value={feature} onChange={(e) => setFeature(e.target.value)} className="min-h-32" aria-invalid={!!err || undefined} />
          {err && <p className="text-caption text-destructive" role="alert">{err}</p>}
        </div>
      </div>
    </Dialog>
  );
}
