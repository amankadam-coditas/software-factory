import { useState } from "react";
import { GitPullRequestArrow } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Empty } from "@/components/ui/empty";
import { Textarea } from "@/components/ui/input";
import { sendChangeRequest } from "@/lib/api";
import type { ChangeRequest } from "@/lib/types";

export function ChangeRequestsCard({ crs }: { crs: ChangeRequest[] }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; t: string } | null>(null);
  const submit = async () => {
    setBusy(true);
    try { await sendChangeRequest(text.trim()); setText(""); setMsg({ ok: true, t: "Change request submitted." }); }
    catch (e) { setMsg({ ok: false, t: "Failed: " + (e as Error).message }); }
    setBusy(false);
  };
  const rows = crs.slice().reverse();
  return (
    <Card>
      <CardHeader title="Change requests" count={crs.length} />
      <CardContent className="flex flex-col gap-2">
        <Textarea value={text} onChange={(e) => setText(e.target.value)} placeholder="Describe the change" aria-label="Change request"
          onKeyDown={(e) => { if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && text.trim()) void submit(); }} />
        <div className="flex items-center gap-2">
          <Button disabled={busy || !text.trim()} onClick={submit}>Submit</Button>
          <span className="text-caption text-muted-foreground">Ctrl + Enter to submit</span>
          {msg && <span role="status" className={msg.ok ? "ml-auto text-label text-muted-foreground" : "ml-auto text-label text-destructive"}>{msg.t}</span>}
        </div>
      </CardContent>
      {rows.length === 0 ? (
        <div className="flex border-t border-border"><Empty icon={GitPullRequestArrow} title="No change requests" description="Submitted requests are planned as delta tasks and absorbed into the run." /></div>
      ) : (
        <ul className="border-t border-border">
          {rows.map((c) => {
            const s = c.failed ? ["Failed", "bad"] as const : c.absorbed ? ["Absorbed", "ok"] as const : c.planned ? ["Planned", "info"] as const : ["Received", "neutral"] as const;
            return (
              <li key={c.id} className="flex min-h-9 items-center gap-3 px-4 py-1.5 transition-colors duration-150 ease-ui-out hover:bg-surface-hover">
                <span className="font-mono text-caption tabular-nums text-muted-foreground">{c.id}</span>
                <span className="min-w-0 flex-1 truncate text-body" title={c.text}>{c.text}</span>
                <Badge tone={s[1]}>{s[0]}</Badge>
              </li>
            );
          })}
        </ul>
      )}
    </Card>
  );
}
