import { CloudOff, Loader2 } from "lucide-react";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { ago } from "@/lib/format";
import { useNow, type ControlRoom } from "@/lib/useControlRoom";

/** Grace period before a dropped stream counts as stale: EventSource reconnects in ~3s. */
const GRACE_MS = 5000;
/** State polls every 10s; older than this means the server stopped answering. */
const STATE_STALE_MS = 25000;

/** Says so when what's on screen may be out of date: the event stream dropped or polls fail. */
export function StaleBanner({ cr }: { cr: ControlRoom }) {
  const now = useNow();
  const streamDown = cr.conn !== "live" && cr.connSince > 0 && now - cr.connSince > GRACE_MS;
  const stateOld = cr.stateAt > 0 && now - cr.stateAt > STATE_STALE_MS;
  if (!cr.loaded || (!streamDown && !stateOld)) return null;
  const offline = stateOld;
  return (
    <Card role="status" className="animate-enter-fade flex-row items-center gap-3 border-warning/40 bg-warning/5 px-4 py-3">
      {offline ? <CloudOff className="size-4 shrink-0 text-warning" /> : <Loader2 className="size-4 shrink-0 animate-spin text-warning" />}
      <div className="min-w-0 flex-1 text-label">
        <span className="font-medium">{offline ? "Can't reach the factory server." : "Live updates interrupted, reconnecting…"}</span>{" "}
        <span className="text-muted-foreground">
          What you see was last updated {ago(cr.stateAt, now)}{offline ? "; the run itself may still be going." : "; figures still refresh every 10 seconds."}
        </span>
      </div>
      <Button variant="outline" size="sm" onClick={() => void cr.reload()}>Refresh now</Button>
    </Card>
  );
}
