import { Bell, BellOff, ChevronRight, Moon, Play, Sun } from "lucide-react";
import type { Attention } from "@/lib/notify";
import { Button } from "@/components/ui/button";
import { Tip } from "@/components/ui/tooltip";
import { fmtSecs } from "@/lib/format";
import { useNow, type useControlRoom } from "@/lib/useControlRoom";
import { HarnessChip } from "./HarnessChip";
import { RunControls, type RunControlsApi } from "./RunControls";

export function useFreeze(cr: ReturnType<typeof useControlRoom>) {
  const now = useNow();
  const secs = cr.state?.deadline?.seconds_to_freeze;
  if (secs == null) return "No freeze set";
  return fmtSecs(secs - (now - cr.stateAt) / 1000);
}
export function useTelemetryText(cr: ReturnType<typeof useControlRoom>) {
  useNow();
  const t = cr.state?.telemetry;
  if (!t || !t.configured) return "Not configured";
  if (!cr.tel) return "None yet";
  const age = cr.tel.at ? Math.round((Date.now() - cr.tel.at) / 1000) + "s ago" : "never delivered";
  return (cr.tel.status != null ? "HTTP " + cr.tel.status : "Failed") + " · " + age;
}

function NotifyToggle({ att }: { att: Attention }) {
  if (!att.supported) return null;
  const label = att.perm === "denied" ? "Notifications are blocked for this site in the browser settings"
    : att.on ? "Notifications on: escalations and run outcomes while this tab is in the background"
    : "Notify me about escalations and run outcomes";
  return (
    <Tip label={label}>
      <Button variant="ghost" size="icon-sm" onClick={() => void att.toggle()} aria-pressed={att.on} aria-label="Notifications" disabled={att.perm === "denied"}>
        {att.on ? <Bell className="text-brand" /> : <BellOff />}
      </Button>
    </Tip>
  );
}

export function Header({ cr, ctl, att, title, dark, onTheme, canStart, onStart }: {
  cr: ReturnType<typeof useControlRoom>; ctl: RunControlsApi; att: Attention; title: string; dark: boolean; onTheme: () => void; canStart: boolean; onStart: () => void;
}) {
  const freeze = useFreeze(cr);
  const tel = useTelemetryText(cr);
  return (
    <header className="flex h-12 shrink-0 items-center gap-2 border-b bg-background px-4 text-body">
      <span className="hidden text-muted-foreground sm:inline">Control room</span>
      <ChevronRight className="hidden size-3 text-faint-foreground sm:block" aria-hidden />
      <span className="truncate font-medium">{title}</span>
      <div className="flex-1" />
      <div className="hidden items-center gap-4 text-label text-muted-foreground lg:flex">
        <span>Freeze in <b className="font-medium tabular-nums text-foreground">{freeze}</b></span>
        <span>Telemetry <b className="font-medium text-foreground">{tel}</b></span>
      </div>
      <HarnessChip harness={cr.state?.harness} />
      <Tip label={dark ? "Light mode" : "Dark mode"} shortcut="T">
        <Button variant="ghost" size="icon-sm" onClick={onTheme} aria-label="Toggle theme">{dark ? <Sun /> : <Moon />}</Button>
      </Tip>
      <NotifyToggle att={att} />
      <RunControls cr={cr} ctl={ctl} />
      {canStart && (
        <Tip label="Start a run" shortcut="N">
          <Button size="sm" onClick={onStart}><Play className="size-3.5" />Start run</Button>
        </Tip>
      )}
    </header>
  );
}
