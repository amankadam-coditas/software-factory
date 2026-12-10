import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input, Label, Textarea } from "@/components/ui/input";
import { startRun } from "@/lib/api";

export function StartRunDialog({ open, onOpenChange, onStarted, boundRepo }: { open: boolean; onOpenChange: (o: boolean) => void; onStarted: () => void; boundRepo?: string | null }) {
  const [repo, setRepo] = useState("");
  const [feature, setFeature] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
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
        <Button disabled={busy || !feature.trim()} onClick={go}>Start run</Button>
      </>}>
      <div className="flex flex-col gap-4">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="s-repo">Repository path</Label>
          <Input id="s-repo" value={boundRepo ?? repo} readOnly={!!boundRepo} onChange={(e) => setRepo(e.target.value)}
            placeholder="Path to a local git repo" className={boundRepo ? "font-mono text-caption" : undefined} />
          <p className="text-caption text-muted-foreground">
            {boundRepo ? "This server is bound to this repo. Restart it with a different --repo to switch." : "Path to a local git repo."}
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
