import { useState } from "react";
import { Loader2, Play, RotateCw, Square } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Tip } from "@/components/ui/tooltip";
import { resumeRun, stopRun } from "@/lib/api";
import { sentence } from "@/lib/format";
import type { ControlRoom } from "@/lib/useControlRoom";

/** Stop a run this server owns, or resume one that was stopped (from here, Ctrl+C or a restart). */
export function useRunControls(cr: ControlRoom) {
  const [busy, setBusy] = useState<"stop" | "resume" | null>(null);
  const [err, setErr] = useState("");
  const act = async (which: "stop" | "resume") => {
    setBusy(which); setErr("");
    try { await (which === "stop" ? stopRun() : resumeRun()); await cr.reload(); return true; }
    catch (e) { setErr((e as Error).message); return false; }
    finally { setBusy(null); }
  };
  return { busy, err, stop: () => act("stop"), resume: () => act("resume"), clearErr: () => setErr("") };
}
export type RunControlsApi = ReturnType<typeof useRunControls>;

export function ResumeButton({ ctl, size = "sm" }: { ctl: RunControlsApi; size?: "sm" | "xs" }) {
  return (
    <Button size={size} onClick={() => void ctl.resume()} disabled={!!ctl.busy}>
      {ctl.busy === "resume" ? <Loader2 className="animate-spin" /> : <Play className="size-3.5" />}Resume
    </Button>
  );
}

export function RunControls({ cr, ctl }: { cr: ControlRoom; ctl: RunControlsApi }) {
  const [confirm, setConfirm] = useState(false);
  const st = cr.state;
  const current = st?.current_task_id ? st.tasks?.find((t) => t.id === st.current_task_id) : undefined;
  if (st?.stoppable) return (
    <>
      <Tip label="Stop the run. You can resume it later.">
        <Button size="sm" variant="outline" onClick={() => { ctl.clearErr(); setConfirm(true); }} disabled={!!ctl.busy}>
          {ctl.busy === "stop" ? <Loader2 className="animate-spin" /> : <Square className="size-3 fill-current" />}Stop
        </Button>
      </Tip>
      <Dialog open={confirm} onOpenChange={setConfirm} title="Stop the run?"
        description="Committed work is kept. You can resume from where it stopped."
        footer={<>
          <Button variant="outline" onClick={() => setConfirm(false)}>Keep running</Button>
          <Button variant="destructive" disabled={!!ctl.busy} onClick={async () => { if (await ctl.stop()) setConfirm(false); }}>
            {ctl.busy === "stop" && <Loader2 className="animate-spin" />}Stop run
          </Button>
        </>}>
        <ul className="flex list-disc flex-col gap-1.5 pl-5 text-body text-muted-foreground">
          <li>Stage: <span className="text-foreground">{sentence(st.stage ?? "IDLE")}</span></li>
          {current
            ? <li>The agent working on <span className="font-mono text-foreground">{current.id}</span> ({current.title}) is stopped. Its uncommitted changes are discarded and it restarts from its base commit on resume.</li>
            : <li>No task is in progress.</li>}
          <li>Change requests stay queued and are picked up on resume.</li>
        </ul>
        {ctl.err && <p className="mt-3 text-label text-destructive" role="alert">{ctl.err}</p>}
      </Dialog>
    </>
  );
  if (st?.resumable) return (
    <Tip label={`Continue from ${sentence(st.stage ?? "")}`}>
      <span className="inline-flex"><ResumeButton ctl={ctl} /></span>
    </Tip>
  );
  if (st?.running) return (
    <Tip label="Started from the command line: stop it there with Ctrl+C">
      <span className="inline-flex items-center gap-1.5 text-label text-muted-foreground"><RotateCw className="size-3.5" />CLI run</span>
    </Tip>
  );
  return null;
}
