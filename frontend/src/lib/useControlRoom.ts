import { useCallback, useEffect, useRef, useState } from "react";
import { api, answerEscalation as postAnswer } from "./api";
import { CHATTY, EVENT_TYPES, eventKey, toFactoryEvent, type FactoryEvent, type RawEvent } from "./events";
import type { Escalation, RunStateDto } from "./types";

export type ActiveEscalation = { id: string; question: string; proposed: string; deadline: number };
export type Conn = "live" | "reconnecting" | "offline";
export type Tel = { at: number | null; status: number | null | undefined } | null;

/** Events kept in the browser. The server replays its last 200 on connect. */
export const EVENT_BUFFER = 1000;

/** Not worth a line: step_start carries no information, telemetry has its own header slot. */
const skip = (e: RawEvent) => e.type === "telemetry_sent" || (e.type === "agent_event" && e.data?.type === "step_start");

export function useControlRoom(epoch = 0) {
  const [state, setState] = useState<RunStateDto | null>(null);
  const [stateAt, setStateAt] = useState(0);
  const [loaded, setLoaded] = useState(false);
  const [conn, setConnRaw] = useState<Conn>("offline");
  const [connSince, setConnSince] = useState(0);
  const connRef = useRef<Conn>("offline");
  const setConn = useCallback((c: Conn) => {
    if (connRef.current !== c) { connRef.current = c; setConnRaw(c); setConnSince(Date.now()); }
  }, []);
  const [events, setEvents] = useState<FactoryEvent[]>([]);
  const [esc, setEsc] = useState<ActiveEscalation | null>(null);
  const [tel, setTel] = useState<Tel>(null);
  const escRef = useRef<ActiveEscalation | null>(null);
  escRef.current = esc;
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const seen = useRef(new Set<string>());
  const pending = useRef<FactoryEvent[]>([]);
  const flushTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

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
    setState(null); setLoaded(false); setEvents([]); setEsc(null); setTel(null);
    connRef.current = "offline"; setConnRaw("offline"); setConnSince(Date.now());
    seen.current = new Set(); pending.current = [];
    void load();
    const poll = setInterval(load, 10000);
    const es = new EventSource("/api/events");
    es.onopen = () => setConn("live");
    // The factory's own `error` events arrive as SSE messages named "error", which EventSource
    // also hands to onerror. Those carry data; a real connection failure does not.
    es.onerror = (e) => {
      if ((e as MessageEvent).data !== undefined) return;
      setConn(es.readyState === EventSource.CLOSED ? "offline" : "reconnecting");
    };
    const schedule = () => { if (!timer.current) timer.current = setTimeout(() => { timer.current = null; void load(); }, 400); };
    // The replay arrives as a burst of events; batch them into one render.
    const flush = () => {
      flushTimer.current = null;
      const batch = pending.current; pending.current = [];
      if (batch.length) setEvents((l) => (l.length + batch.length > EVENT_BUFFER ? [...l, ...batch].slice(-EVENT_BUFFER) : [...l, ...batch]));
    };
    const onEvent = (type: string) => (m: Event) => {
      let raw: RawEvent;
      try { raw = JSON.parse((m as MessageEvent).data); } catch { return; }
      raw.type ||= type; raw.data ||= {};
      const key = eventKey(raw);
      if (seen.current.has(key)) return;               // server replay after a reconnect
      seen.current.add(key);
      if (seen.current.size > EVENT_BUFFER * 3) seen.current = new Set([...seen.current].slice(-EVENT_BUFFER * 2));
      if (!skip(raw)) {
        pending.current.push(toFactoryEvent(raw));
        if (!flushTimer.current) flushTimer.current = setTimeout(flush, 100);
      }
      const d = raw.data;
      if (type === "escalation_requested") showEscalation({ raised_at: raw.ts, ...(d as Escalation) });
      if (type === "escalation_resolved" || (type === "human_input" && d.kind === "escalation_answer"))
        setEsc((cur) => (!d.id || cur?.id === d.id ? null : cur));
      if (type === "telemetry_sent") setTel((t) => ({ at: d.ok ? Date.parse(raw.ts) : t?.at ?? null, status: d.status }));
      if (!CHATTY.has(type)) schedule();
    };
    for (const type of EVENT_TYPES) es.addEventListener(type, onEvent(type));
    return () => {
      clearInterval(poll); es.close();
      if (timer.current) clearTimeout(timer.current);
      if (flushTimer.current) clearTimeout(flushTimer.current);
      timer.current = null; flushTimer.current = null;
    };
  }, [load, showEscalation, epoch, setConn]);

  const answer = useCallback(async (text: string) => { if (escRef.current) await postAnswer(escRef.current.id, text); }, []);
  return { state, stateAt, loaded, conn, connSince, events, esc, tel, answer, reload: load };
}
export type ControlRoom = ReturnType<typeof useControlRoom>;

/** Re-renders every second; use for countdowns. */
export function useNow(): number {
  const [now, setNow] = useState(Date.now());
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(t); }, []);
  return now;
}
