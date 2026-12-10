import { useCallback, useEffect, useRef, useState } from "react";
import type { FactoryEvent } from "./events";
import { sentence } from "./format";
import type { ControlRoom } from "./useControlRoom";

const KEY = "forgeline.notify";
const BASE_TITLE = "ForgeLine control room";
const supported = () => typeof window !== "undefined" && "Notification" in window;

/** The events worth interrupting an operator for when the tab is in the background. */
export function attentionOf(e: FactoryEvent): { title: string; body?: string } | null {
  const d = e.data;
  switch (e.type) {
    case "escalation_requested": return { title: "ForgeLine needs an answer", body: String(d.question ?? "") };
    case "run_finished": return { title: "Build finished", body: e.title };
    case "run_frozen": return { title: "Run frozen at the deadline", body: e.title };
    case "stage_changed": return d.stage === "FAILED" ? { title: "Run failed", body: "Open the control room for the error." } : null;
    case "error": return d.where === "run" ? { title: "Run crashed", body: String(d.message ?? "") } : null;
    case "cr_failed": return { title: `Change request ${d.cr} failed`, body: String(d.error ?? "") };
    default: return null;
  }
}

/** Browser notifications for escalations and run outcomes while the tab is hidden, and a tab
 *  title that says when an answer is needed. Off until the operator turns it on. */
export function useAttention(cr: ControlRoom) {
  const [on, setOn] = useState(() => supported() && localStorage.getItem(KEY) === "1" && Notification.permission === "granted");
  const [perm, setPerm] = useState<NotificationPermission | "unsupported">(() => (supported() ? Notification.permission : "unsupported"));
  const since = useRef(Date.now());           // the replay on connect is history, not news
  const lastId = useRef(-1);

  const toggle = useCallback(async () => {
    if (!supported()) return;
    if (on) { setOn(false); localStorage.setItem(KEY, "0"); return; }
    const p = Notification.permission === "default" ? await Notification.requestPermission() : Notification.permission;
    setPerm(p);
    const ok = p === "granted";
    setOn(ok); localStorage.setItem(KEY, ok ? "1" : "0");
  }, [on]);

  useEffect(() => {
    const fresh = cr.events.filter((e) => e.id > lastId.current);
    if (!cr.events.length) { lastId.current = -1; return; }
    lastId.current = cr.events[cr.events.length - 1].id;
    if (!on || !supported() || Notification.permission !== "granted") return;
    if (document.visibilityState === "visible" && document.hasFocus()) return;
    for (const e of fresh) {
      if (Date.parse(e.ts) < since.current - 2000) continue;
      const a = attentionOf(e);
      if (!a) continue;
      const n = new Notification(a.title, { body: a.body?.slice(0, 200), tag: `forgeline-${e.type}`, requireInteraction: e.type === "escalation_requested" });
      n.onclick = () => { window.focus(); n.close(); };
    }
  }, [cr.events, on]);

  const stage = cr.state?.stage;
  const esc = !!cr.esc;
  const stopped = !!cr.state?.resumable;
  useEffect(() => {
    document.title = esc ? `(!) Answer needed · ${BASE_TITLE}`
      : stage === "FAILED" ? `Failed · ${BASE_TITLE}`
      : stopped ? `Stopped · ${BASE_TITLE}`
      : cr.state?.running && stage ? `${sentence(stage)} · ${BASE_TITLE}`
      : BASE_TITLE;
  }, [esc, stage, stopped, cr.state?.running]);

  return { on, perm, toggle, supported: supported() };
}
export type Attention = ReturnType<typeof useAttention>;
