import { useState } from "react";
import { Bot, ChevronRight, CircleDot, Sparkles } from "lucide-react";
import { cn } from "@/lib/cn";
import type { Category, FactoryEvent } from "@/lib/events";
import type { Tone } from "@/lib/types";

const ICON: Record<Category, typeof Bot> = { milestone: CircleDot, agent: Bot, llm: Sparkles };
const ICON_TONE: Record<Tone, string> = {
  neutral: "text-faint-foreground", info: "text-brand", ok: "text-success", warn: "text-warning", bad: "text-destructive",
};
export const timeOf = (ts: string) => new Date(ts).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });

/** One event: time, kind icon, optional task chip, readable title; click to expand the detail. */
export function EventRow({ e, showTask = true, onTask }: { e: FactoryEvent; showTask?: boolean; onTask?: (id: string) => void }) {
  const [open, setOpen] = useState(false);
  const Icon = ICON[e.category];
  const iconTone = e.category === "llm" && e.tone === "neutral" ? "text-brand/70" : ICON_TONE[e.tone];
  const titleTone = e.tone === "bad" ? "text-destructive" : e.tone === "warn" ? "text-warning" : e.category === "milestone" ? "text-foreground" : "text-muted-foreground";
  const expandable = !!e.detail;
  return (
    <li className="group px-4 hover:bg-surface-hover">
      <div className="flex min-h-7 items-start gap-2 py-1">
        <span className="w-[8ch] shrink-0 pt-px font-mono text-caption tabular-nums text-faint-foreground">{timeOf(e.ts)}</span>
        <Icon className={cn("mt-0.5 size-3.5 shrink-0", iconTone)} aria-label={e.category} />
        {showTask && e.task && (onTask
          ? <button type="button" onClick={() => onTask(e.task!)} className="shrink-0 cursor-pointer rounded-sm bg-muted px-1 font-mono text-caption text-muted-foreground outline-none hover:bg-surface-selected hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring/50">{e.task}</button>
          : <span className="shrink-0 rounded-sm bg-muted px-1 font-mono text-caption text-muted-foreground">{e.task}</span>)}
        <button type="button" disabled={!expandable} onClick={() => setOpen((o) => !o)} aria-expanded={expandable ? open : undefined}
          className={cn("flex min-w-0 flex-1 items-start gap-1 text-left text-label outline-none disabled:cursor-text", expandable && "cursor-pointer focus-visible:underline", titleTone, e.category === "milestone" && "font-medium")}>
          <span className={cn("min-w-0 flex-1 break-words", !open && "line-clamp-2")}>{e.title}</span>
          {expandable && <ChevronRight className={cn("mt-0.5 size-3.5 shrink-0 text-faint-foreground transition-transform duration-150 ease-ui-out", open && "rotate-90")} />}
        </button>
      </div>
      {open && e.detail && (
        <pre className="scrollbar-slim mb-1.5 ml-[calc(8ch+1.5rem)] max-h-72 overflow-auto rounded-md bg-muted/60 p-2 font-mono text-caption/5 break-words whitespace-pre-wrap text-foreground">{e.detail}</pre>
      )}
    </li>
  );
}
