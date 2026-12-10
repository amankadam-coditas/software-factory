import { useEffect, useMemo, useRef, useState } from "react";
import { Activity, Check, Copy, Pause, Play, Search, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Empty } from "@/components/ui/empty";
import { Input } from "@/components/ui/input";
import { Segmented } from "@/components/ui/tabs";
import { Tip } from "@/components/ui/tooltip";
import { eventLine, isProblem, type FactoryEvent } from "@/lib/events";
import { EVENT_BUFFER } from "@/lib/useControlRoom";
import type { Task } from "@/lib/types";
import { EventRow } from "./EventList";

type Filter = "all" | "milestone" | "agent" | "llm" | "problems";
const match = (f: Filter) => (e: FactoryEvent) =>
  f === "all" ? true : f === "problems" ? isProblem(e) : e.category === f;

export function LiveLog({ events, tasks, onOpenTask }: { events: FactoryEvent[]; tasks?: Task[]; onOpenTask?: (id: string) => void }) {
  const [filter, setFilter] = useState<Filter>("all");
  const [task, setTask] = useState("");
  const [q, setQ] = useState("");
  const [pausedAt, setPausedAt] = useState<number | null>(null);   // id of the last event shown while paused
  const [copied, setCopied] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const stick = useRef(true);

  const counts = useMemo(() => {
    const c = { all: events.length, milestone: 0, agent: 0, llm: 0, problems: 0 };
    for (const e of events) { c[e.category]++; if (isProblem(e)) c.problems++; }
    return c;
  }, [events]);
  const taskIds = useMemo(() => {
    const ids = new Set<string>((tasks ?? []).map((t) => t.id));
    for (const e of events) if (e.task) ids.add(e.task);
    return [...ids];
  }, [events, tasks]);
  const known = useMemo(() => new Set((tasks ?? []).map((t) => t.id)), [tasks]);

  const needle = q.trim().toLowerCase();
  const visible = useMemo(() => events.filter((e) =>
    (pausedAt == null || e.id <= pausedAt) && match(filter)(e) && (!task || e.task === task) &&
    (!needle || e.title.toLowerCase().includes(needle) || (e.detail?.toLowerCase().includes(needle) ?? false))),
  [events, pausedAt, filter, task, needle]);
  const newWhilePaused = pausedAt == null ? 0 : events.filter((e) => e.id > pausedAt).length;

  useEffect(() => { const el = ref.current; if (el && stick.current && pausedAt == null) el.scrollTop = el.scrollHeight; }, [visible, pausedAt]);

  const copy = async () => {
    try { await navigator.clipboard.writeText(visible.map(eventLine).join("\n")); setCopied(true); setTimeout(() => setCopied(false), 1500); } catch { /* clipboard blocked */ }
  };
  const label = (name: string, n: number) => (n ? `${name} ${n}` : name);
  const filtered = filter !== "all" || !!task || !!needle;

  return (
    <Card>
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-2">
        <h2 className="mr-1 text-body font-semibold">Live log</h2>
        <div className="overflow-x-auto [scrollbar-width:none]">
          <Segmented value={filter} onValueChange={setFilter} items={[
            { value: "all", label: "All" }, { value: "milestone", label: label("Milestones", counts.milestone) },
            { value: "agent", label: label("Agent", counts.agent) }, { value: "llm", label: label("LLM", counts.llm) },
            { value: "problems", label: label("Problems", counts.problems) },
          ]} />
        </div>
        <div className="ml-auto flex items-center gap-1.5">
          <select value={task} onChange={(e) => setTask(e.target.value)} aria-label="Filter by task"
            className="h-8 cursor-pointer rounded-input border border-input bg-transparent px-2 text-label outline-none hover:border-ring/70 focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 dark:bg-input/30">
            <option value="">All tasks</option>
            {taskIds.map((id) => <option key={id} value={id}>{id}</option>)}
          </select>
          <div className="relative">
            <Search className="pointer-events-none absolute top-1/2 left-2 size-3.5 -translate-y-1/2 text-muted-foreground" />
            <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search" aria-label="Search the log" className="w-40 pl-7" />
          </div>
          <Tip label={pausedAt == null ? "Pause the log" : "Resume"}>
            <Button variant="outline" size="icon" aria-label={pausedAt == null ? "Pause the log" : "Resume the log"} aria-pressed={pausedAt != null}
              onClick={() => setPausedAt((p) => (p == null ? events.at(-1)?.id ?? 0 : null))}>
              {pausedAt == null ? <Pause /> : <Play />}
            </Button>
          </Tip>
          <Tip label="Copy the lines shown">
            <Button variant="outline" size="icon" aria-label="Copy the lines shown" onClick={() => void copy()} disabled={!visible.length}>
              {copied ? <Check className="text-success" /> : <Copy />}
            </Button>
          </Tip>
        </div>
      </div>

      {pausedAt != null && (
        <button type="button" onClick={() => setPausedAt(null)}
          className="flex h-8 cursor-pointer items-center justify-center gap-1.5 border-b border-border bg-warning/8 text-label text-foreground hover:bg-warning/12">
          <Pause className="size-3.5 text-warning" />Paused{newWhilePaused ? ` · ${newWhilePaused} new ${newWhilePaused === 1 ? "event" : "events"}` : ""} · click to resume
        </button>
      )}

      {events.length === 0 ? (
        <Empty icon={Activity} title="Nothing yet" description="Run milestones, agent steps and LLM calls stream in here while a run is active." />
      ) : visible.length === 0 ? (
        <Empty icon={Search} title="No matching events" description="Nothing in the log matches these filters.">
          {filtered && <Button variant="outline" size="sm" onClick={() => { setFilter("all"); setTask(""); setQ(""); }}><X />Clear filters</Button>}
        </Empty>
      ) : (
        <div ref={ref} onScroll={(e) => { const el = e.currentTarget; stick.current = el.scrollTop + el.clientHeight >= el.scrollHeight - 20; }}
          className="scrollbar-slim h-[min(640px,calc(100svh-15rem))] min-h-80 overflow-auto">
          <ul className="py-1">
            {visible.map((e) => <EventRow key={e.id} e={e} onTask={onOpenTask && e.task && known.has(e.task) ? onOpenTask : undefined} />)}
          </ul>
        </div>
      )}
      <div className="border-t border-border px-4 py-1.5 text-caption text-muted-foreground">
        {visible.length === events.length ? `${events.length} events` : `${visible.length} of ${events.length} events`} · the browser keeps the last {EVENT_BUFFER}
      </div>
    </Card>
  );
}
