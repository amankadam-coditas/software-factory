import type { Tone } from "./types";

export function fmtSecs(s: number | null | undefined): string {
  if (s == null || s > 1e8) return "No freeze set";
  const neg = s < 0; s = Math.abs(Math.round(s));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60;
  return (neg ? "-" : "") + (h ? h + "h " : "") + String(m).padStart(h ? 2 : 1, "0") + "m " + String(x).padStart(2, "0") + "s";
}
export const stageTone = (st: string): Tone =>
  st === "FAILED" ? "bad" : st === "DONE" || st === "LISTEN" ? "ok" : st === "WAITING_FOR_HUMAN" ? "warn" : st === "IDLE" ? "neutral" : "info";
export const phaseTone = (p: string): Tone => (p === "LOCKDOWN" ? "bad" : p === "WRAP_UP" || p === "LEAN" ? "warn" : "ok");
export const taskTone = (s: string): Tone =>
  s === "DONE" ? "ok" : s === "SKIPPED" || s === "NEEDS_REPLAN" ? "warn" : s === "RUNNING" || s === "VERIFYING" ? "info" : s === "FAILED" ? "bad" : "neutral";
export const sentence = (s: string) => { const t = s.replace(/_/g, " ").toLowerCase(); return t.charAt(0).toUpperCase() + t.slice(1); };

/** "12s ago", "4m ago", "3h ago", "2d ago" for a timestamp (ISO string or epoch ms). */
export function ago(ts: string | number, now = Date.now()): string {
  const t = typeof ts === "number" ? ts : Date.parse(ts);
  const s = Math.max(0, Math.round((now - t) / 1000));
  return s < 5 ? "just now" : s < 60 ? `${s}s ago` : s < 3600 ? `${Math.floor(s / 60)}m ago` : s < 86400 ? `${Math.floor(s / 3600)}h ago` : `${Math.floor(s / 86400)}d ago`;
}
export const usd = (n: number, dp = 2) => "$" + n.toFixed(dp);
