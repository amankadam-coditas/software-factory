import { useEffect, useRef } from "react";
import { Activity } from "lucide-react";
import { Card, CardHeader } from "@/components/ui/card";
import { Empty } from "@/components/ui/empty";
import { cn } from "@/lib/cn";
import type { LogEntry } from "@/lib/types";

export function LiveLog({ log }: { log: LogEntry[] }) {
  const ref = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  useEffect(() => { const el = ref.current; if (el && stick.current) el.scrollTop = el.scrollHeight; }, [log]);
  return (
    <Card>
      <CardHeader title="Live log" count={log.length}><span className="text-caption text-muted-foreground">Last 100 LLM calls and agent events</span></CardHeader>
      {log.length === 0 ? (
        <Empty icon={Activity} title="Nothing yet" description="LLM calls and agent events stream in here while a run is active." />
      ) : (
        <div ref={ref} onScroll={(e) => { const el = e.currentTarget; stick.current = el.scrollTop + el.clientHeight >= el.scrollHeight - 20; }}
          className="scrollbar-slim h-[560px] overflow-auto py-1 font-mono text-caption/5">
          {log.map((e) => (
            <div key={e.id} className="flex gap-2 px-4 py-0.5 break-all whitespace-pre-wrap hover:bg-surface-hover">
              <span className="shrink-0 tabular-nums text-faint-foreground">{new Date(e.ts).toLocaleTimeString()}</span>
              <span className={cn(e.kind === "llm" && "text-brand", e.kind === "error" && "text-destructive")}>{e.text}</span>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}
