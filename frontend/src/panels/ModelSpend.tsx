import { ArrowRight, Shuffle } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Tip } from "@/components/ui/tooltip";
import { ago, sentence, usd } from "@/lib/format";
import type { FailoverRoute, ModelSpend } from "@/lib/types";

/** "mistralai/mistral-large" → name "mistral-large", provider "mistralai". */
export function splitModel(id: string) {
  const i = id.lastIndexOf("/");
  return i < 0 ? { name: id, provider: "" } : { name: id.slice(i + 1), provider: id.slice(0, i) };
}
export const compact = (n: number) => Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 }).format(n);
const secs = (ms: number) => (ms >= 10000 ? `${Math.round(ms / 1000)}s` : `${(ms / 1000).toFixed(1)}s`);

function ModelName({ id }: { id: string }) {
  const { name, provider } = splitModel(id);
  return (
    <span className="flex min-w-0 flex-col" title={id}>
      <span className="truncate font-medium">{name}</span>
      {provider && <span className="truncate text-caption text-muted-foreground">{provider}</span>}
    </span>
  );
}

function ShareBar({ pct, label }: { pct: number; label: string }) {
  return (
    <div className="h-1.5 w-full rounded-full bg-muted" role="img" aria-label={label}>
      <div className="h-full rounded-full bg-chart-1" style={{ width: `${Math.max(pct, pct > 0 ? 2 : 0)}%` }} />
    </div>
  );
}

/** Spend per model: one row each, most expensive first, with its share of the total cost. */
export function ModelSpendTable({ models, compactRows }: { models: ModelSpend[]; compactRows?: number }) {
  const total = models.reduce((s, m) => s + m.cost_usd, 0);
  const totalCalls = models.reduce((s, m) => s + m.calls, 0);
  const rows = compactRows ? models.slice(0, compactRows) : models;
  if (!models.length) return <p className="text-caption text-muted-foreground">No model calls yet.</p>;
  if (compactRows) {
    return (
      <ul className="flex flex-col gap-2.5">
        {rows.map((m) => {
          const pct = total > 0 ? (m.cost_usd / total) * 100 : totalCalls ? (m.calls / totalCalls) * 100 : 0;
          return (
            <li key={m.model} className="flex flex-col gap-1">
              <div className="flex items-baseline gap-2 text-body">
                <span className="min-w-0 flex-1 truncate" title={m.model}>{splitModel(m.model).name}</span>
                <span className="shrink-0 text-caption tabular-nums text-muted-foreground">{m.calls} {m.calls === 1 ? "call" : "calls"}</span>
                <span className="w-16 shrink-0 text-right font-medium tabular-nums">{usd(m.cost_usd, 4)}</span>
              </div>
              <ShareBar pct={pct} label={`${Math.round(pct)}% of spend`} />
            </li>
          );
        })}
        {models.length > rows.length && <li className="text-caption text-muted-foreground">+{models.length - rows.length} more</li>}
      </ul>
    );
  }
  return (
    <div className="-mx-4 overflow-x-auto">
      <table className="w-full min-w-[680px] text-body">
        <thead>
          <tr className="border-b border-border text-left text-caption text-muted-foreground">
            <th scope="col" className="w-[30%] py-2 pl-4 font-medium">Model</th>
            <th scope="col" className="w-[16%] py-2 font-medium">Share of spend</th>
            <th scope="col" className="py-2 text-right font-medium">Cost</th>
            <th scope="col" className="py-2 text-right font-medium">Calls</th>
            <th scope="col" className="py-2 text-right font-medium">Tokens in / out</th>
            <th scope="col" className="py-2 text-right font-medium">Avg latency</th>
            <th scope="col" className="py-2 pr-4 text-right font-medium">Errors</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((m) => {
            const pct = total > 0 ? (m.cost_usd / total) * 100 : 0;
            const stages = Object.entries(m.stages).map(([s, c]) => `${sentence(s)} ${usd(c, 4)}`).join(" · ");
            return (
              <tr key={m.model} className="border-b border-border last:border-0">
                <td className="max-w-0 py-2 pl-4">
                  <div className="flex items-center gap-2">
                    <ModelName id={m.model} />
                    {m.landed_after_failover > 0 && (
                      <Tip label={`${m.landed_after_failover} ${m.landed_after_failover === 1 ? "call was" : "calls were"} served here after an earlier model failed`}>
                        <Badge tone="warn" className="shrink-0"><Shuffle />{m.landed_after_failover}</Badge>
                      </Tip>
                    )}
                  </div>
                </td>
                <td className="py-2 pr-4">
                  <div className="flex items-center gap-2">
                    <ShareBar pct={pct} label={`${Math.round(pct)}% of spend`} />
                    <span className="w-9 shrink-0 text-right text-caption tabular-nums text-muted-foreground">{Math.round(pct)}%</span>
                  </div>
                </td>
                <td className="py-2 text-right font-medium tabular-nums">
                  <Tip label={stages || "No cost by stage"}>
                    <span>{usd(m.cost_usd, 4)}{m.estimated_calls > 0 && <span className="text-muted-foreground" aria-label={`${m.estimated_calls} estimated`}>*</span>}</span>
                  </Tip>
                </td>
                <td className="py-2 text-right tabular-nums">{m.calls}</td>
                <td className="py-2 text-right tabular-nums" title={`${m.prompt_tokens.toLocaleString()} in (${m.cached_tokens.toLocaleString()} cached) / ${m.completion_tokens.toLocaleString()} out`}>
                  {compact(m.prompt_tokens)} / {compact(m.completion_tokens)}
                </td>
                <td className="py-2 text-right tabular-nums">{m.calls ? secs(m.avg_latency_ms) : "—"}</td>
                <td className={m.errors ? "py-2 pr-4 text-right tabular-nums text-destructive" : "py-2 pr-4 text-right tabular-nums text-muted-foreground"}>{m.errors}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {models.some((m) => m.estimated_calls > 0) && (
        <p className="px-4 pt-2 text-caption text-muted-foreground">* Some calls had no price from the provider or the price table, so their cost is estimated.</p>
      )}
    </div>
  );
}

/** Where calls went when a model failed: "a → b, 3 times (HTTP 429 ×2, 503 ×1)". */
export function FailoverRoutes({ routes, now }: { routes: FailoverRoute[]; now: number }) {
  if (!routes.length) return <p className="text-caption text-muted-foreground">No failovers: every call was served by the first model tried.</p>;
  return (
    <ul className="flex flex-col gap-2">
      {routes.map((r) => (
        <li key={r.from + ">" + r.to} className="flex flex-wrap items-center gap-x-2 gap-y-1 text-body">
          <span className="truncate font-medium" title={r.from}>{splitModel(r.from).name}</span>
          <ArrowRight className="size-3.5 shrink-0 text-muted-foreground" aria-label="failed over to" />
          <span className="truncate font-medium" title={r.to}>{splitModel(r.to).name}</span>
          <span className="text-caption tabular-nums text-muted-foreground">{r.count} {r.count === 1 ? "time" : "times"}</span>
          {Object.entries(r.statuses).map(([s, n]) => (
            <Badge key={s} tone={s === "429" ? "warn" : "bad"} className="tabular-nums">{s === "?" ? "No status" : `HTTP ${s}`}{n > 1 ? ` ×${n}` : ""}</Badge>
          ))}
          {r.last_at && <span className="text-caption text-muted-foreground">last {ago(r.last_at, now)}</span>}
        </li>
      ))}
    </ul>
  );
}
