import { useCallback, useEffect, useRef, useState } from "react";
import { api, answerEscalation as postAnswer } from "./api";
import type { Escalation, LogEntry, RunStateDto } from "./types";

const STATE_EVENTS = new Set(["stage_changed", "phase_changed", "task_status", "commit", "push", "run_started", "run_resumed",
  "run_finished", "run_frozen", "cr_received", "cr_planning", "cr_absorbed", "test_run", "rollback", "error", "human_input",
  "lockdown_started", "budget_exhausted", "failover", "qa_report", "gate_report", "telemetry_sent"]);
const EVENT_TYPES = [...new Set(["llm_call", "agent_event", "escalation_requested", "escalation_resolved", ...STATE_EVENTS])];

export type ActiveEscalation = { id: string; question: string; proposed: string; deadline: number };
export type Conn = "live" | "reconnecting" | "offline";
export type Tel = { at: number | null; status: number | null | undefined } | null;

let logSeq = 0;
function toLog(type: string, ts: string, d: Record<string, any>): LogEntry {
  if (type === "llm_call")
    return { id: ++logSeq, ts, kind: "llm", text: `${d.model} task=${d.task} ${d.stage} ${d.prompt_tokens}+${d.completion_tokens}tok $${d.cost_usd} ${d.latency_ms}ms HTTP ${d.status}` };
  if (type === "error") return { id: ++logSeq, ts, kind: "error", text: `ERROR ${d.message}` };
  const rest = { ...d }; delete rest.task; delete rest.stage;
  return { id: ++logSeq, ts, kind: "agent", text: `task=${d.task} ${d.stage || ""} ${JSON.stringify(rest).slice(0, 300)}` };
}

export function useControlRoom(epoch = 0) {
  const [state, setState] = useState<RunStateDto | null>(null);
  const [stateAt, setStateAt] = useState(0);
  const [loaded, setLoaded] = useState(false);
  const [conn, setConn] = useState<Conn>("offline");
  const [log, setLog] = useState<LogEntry[]>([]);
  const [esc, setEsc] = useState<ActiveEscalation | null>(null);
  const [tel, setTel] = useState<Tel>(null);
  const escRef = useRef<ActiveEscalation | null>(null);
  escRef.current = esc;
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const showEscalation = useCallback((e: Escalation, fallbackTimeout?: number) => {
    const raised = e.raised_at ? Date.parse(e.raised_at) : Date.now();
    setEsc({ id: e.id, question: e.question, proposed: e.proposed_default,
      deadline: raised + (e.timeout_s || fallbackTimeout || 90) * 1000 });
  }, []);

  const load = useCallback(async () => {
    try {
      const st: RunStateDto = await (await api("/api/state")).json();
      setState(st); setStateAt(Date.now()); setLoaded(true);
      const t = st.telemetry;
      if (t?.configured && (t.last_sent_at || t.last_status != null))
        setTel({ at: t.last_sent_at ? Date.parse(t.last_sent_at) : null, status: t.last_status });
      if (!escRef.current && st.escalations?.length) showEscalation(st.escalations[0], st.escalation_timeout_s);
    } catch { /* keep last state */ }
  }, [showEscalation]);

  useEffect(() => {
    setState(null); setLoaded(false); setLog([]); setEsc(null); setTel(null);
    void load();
    const poll = setInterval(load, 10000);
    const es = new EventSource("/api/events");
    es.onopen = () => setConn("live");
    es.onerror = () => setConn("reconnecting");
    const schedule = () => { if (!timer.current) timer.current = setTimeout(() => { timer.current = null; void load(); }, 400); };
    for (const type of EVENT_TYPES) {
      es.addEventListener(type, (m) => {
        const ev = JSON.parse((m as MessageEvent).data);
        if (type === "llm_call" || type === "agent_event" || type === "error")
          setLog((l) => [...l, toLog(type, ev.ts, ev.data || {})].slice(-100));
        if (type === "escalation_requested") showEscalation({ raised_at: ev.ts, ...ev.data });
        if (type === "escalation_resolved" || (type === "human_input" && ev.data.kind === "escalation_answer"))
          setEsc((cur) => (!ev.data.id || cur?.id === ev.data.id ? null : cur));
        if (type === "telemetry_sent") setTel((t) => ({ at: ev.data.ok ? Date.parse(ev.ts) : t?.at ?? null, status: ev.data.status }));
        else if (STATE_EVENTS.has(type) || type.startsWith("escalation")) schedule();
      });
    }
    return () => { clearInterval(poll); es.close(); if (timer.current) clearTimeout(timer.current); };
  }, [load, showEscalation, epoch]);

  const answer = useCallback(async (text: string) => { if (escRef.current) await postAnswer(escRef.current.id, text); }, []);
  return { state, stateAt, loaded, conn, log, esc, tel, answer, reload: load };
}

/** Re-renders every second; use for countdowns. */
export function useNow(): number {
  const [now, setNow] = useState(Date.now());
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(t); }, []);
  return now;
}
