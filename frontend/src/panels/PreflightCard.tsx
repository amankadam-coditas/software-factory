import { useState } from "react";
import { CheckCircle2, Loader2, ShieldCheck, XCircle } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { Empty } from "@/components/ui/empty";
import { runPreflight } from "@/lib/api";
import type { PreflightDto, Project } from "@/lib/types";

export function PreflightCard({ project }: { project?: Project }) {
  const [res, setRes] = useState<PreflightDto | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [forId, setForId] = useState<string | undefined>();
  const run = async () => {
    setBusy(true); setErr("");
    try { setRes(await runPreflight(project?.id)); setForId(project?.id); } catch (e) { setErr((e as Error).message); }
    setBusy(false);
  };
  const stale = res && forId !== project?.id;
  const failed = res?.checks.filter((c) => !c.ok).length ?? 0;
  return (
    <Card>
      <CardHeader title="Preflight">
        {res && !stale && <Badge tone={res.ok ? "ok" : "bad"}>{res.ok ? "All checks passed" : `${failed} failed`}</Badge>}
        <Button size="sm" onClick={run} disabled={busy || !project}>{busy ? <Loader2 className="animate-spin" /> : <ShieldCheck />}Run checks</Button>
      </CardHeader>
      {err && <p className="px-4 pt-3 text-label text-destructive" role="alert">{err}</p>}
      {!res || stale ? (
        busy ? <div className="flex items-center gap-2 p-6 text-body text-muted-foreground"><Loader2 className="size-4 animate-spin" />Running checks. Model probes can take a few seconds…</div> :
        <Empty icon={ShieldCheck} title={project ? "Check this project before a run" : "Select a project first"}
          description="Models, push access, freeze time, telemetry, skills, OpenCode and budgets are verified so nothing fails an hour in." />
      ) : (
        <>
          <p className="px-4 pt-3 font-mono text-caption text-muted-foreground">{res.repo}</p>
          <ul className="py-1">
            {res.checks.map((c) => (
              <li key={c.name} className="flex items-start gap-3 px-4 py-2 transition-colors duration-150 ease-ui-out hover:bg-surface-hover">
                {c.ok ? <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-success" /> : <XCircle className="mt-0.5 size-4 shrink-0 text-destructive" />}
                <div className="min-w-0 flex-1">
                  <div className="text-body font-medium capitalize">{c.name}</div>
                  {c.detail && <div className="text-label break-words text-muted-foreground">{c.detail}</div>}
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </Card>
  );
}
