import { ChevronRight, Moon, Play, Sun } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Tip } from "@/components/ui/tooltip";
import { fmtSecs } from "@/lib/format";
import { useNow, type useControlRoom } from "@/lib/useControlRoom";
import { HarnessChip } from "./HarnessChip";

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

export function Header({ cr, title, dark, onTheme, canStart, onStart }: {
  cr: ReturnType<typeof useControlRoom>; title: string; dark: boolean; onTheme: () => void; canStart: boolean; onStart: () => void;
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
      {canStart && (
        <Tip label="Start a run" shortcut="N">
          <Button size="sm" onClick={onStart}><Play className="size-3.5" />Start run</Button>
        </Tip>
      )}
    </header>
  );
}
