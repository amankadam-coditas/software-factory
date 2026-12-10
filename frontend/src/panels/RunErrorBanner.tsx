import { CircleAlert } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";

/** Shown when a run has failed; the server reports the reason in state.error. */
export function RunErrorBanner({ stage, error }: { stage?: string; error?: string | null }) {
  if (!error) return null;
  return (
    <Card role="alert" className="animate-enter-fade gap-2 border-destructive/30 bg-destructive/5 p-4">
      <div className="flex items-center gap-2">
        <CircleAlert className="size-4 text-destructive" />
        <span className="text-body font-semibold">Run failed</span>
        {stage && <Badge tone="bad" className="ml-auto">{stage === "FAILED" ? "Failed" : stage}</Badge>}
      </div>
      {/does not appear to be a git repository|No such remote|no configured push destination/i.test(error) && (
        <p className="text-label text-muted-foreground">
          The repository has no usable git remote. Add one with <code className="rounded-sm bg-muted px-1 font-mono text-caption">git remote add origin &lt;url&gt;</code>, then start the run again.
        </p>
      )}
      <pre className="m-0 max-h-48 overflow-auto font-mono text-caption/5 break-words whitespace-pre-wrap text-foreground">{error}</pre>
    </Card>
  );
}
