import { useCallback, useEffect, useState, type ReactNode } from "react";
import { ChevronRight, CircleAlert, Code, FileClock, FileDiff, Loader2, RotateCw } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { DiffView, diffFiles } from "@/components/ui/diff";
import { Empty } from "@/components/ui/empty";
import { Segmented } from "@/components/ui/tabs";
import { TaskStatusIcon } from "@/components/ui/task-status";
import { fetchArtifact } from "@/lib/api";
import { cn } from "@/lib/cn";
import { sentence } from "@/lib/format";
import { Markdown } from "@/lib/markdown";
import { Sha } from "@/lib/remote";
import type { Task } from "@/lib/types";

type Kind = "md" | "qa" | "compliance" | "tasks" | "tokens" | "diff";
export const ARTIFACTS: { key: string; label: string; file: string; kind: Kind; writer: string }[] = [
  { key: "spec", label: "Spec", file: "INCEPTION_SPEC.md", kind: "md", writer: "Scout writes the spec at the start of a run." },
  { key: "assumptions", label: "Assumptions", file: "ASSUMPTIONS.md", kind: "md", writer: "Scout records its assumptions at the start of a run." },
  { key: "tasks", label: "Plan", file: "TASKS.json", kind: "tasks", writer: "The planner writes the task plan after Scout." },
  { key: "tokens", label: "Contract tokens", file: "CONTRACT_TOKENS.json", kind: "tokens", writer: "The planner extracts contract tokens with the plan." },
  { key: "repomap", label: "Repo map", file: "REPO_MAP.md", kind: "md", writer: "Scout maps the repository at the start of a run." },
  { key: "qa", label: "QA report", file: "QA_REPORT.json", kind: "qa", writer: "The QA stage writes this after the build." },
  { key: "compliance", label: "Compliance", file: "COMPLIANCE_REPORT.json", kind: "compliance", writer: "The gate writes this before the final push." },
  { key: "diff", label: "Diff", file: "@diff", kind: "diff", writer: "The diff appears once the run has a base commit." },
];

type Body = { text: string; state: "ok" | "missing" | "error" };

export function ArtifactsCard({ sel, onSel, onOpenTask }: { sel: string | undefined; onSel: (key: string) => void; onOpenTask: (id: string) => void }) {
  const a = ARTIFACTS.find((x) => x.key === sel) ?? ARTIFACTS[0];
  const [body, setBody] = useState<Body | null>(null);
  const [loading, setLoading] = useState(false);
  const [raw, setRaw] = useState(false);
  const load = useCallback(async () => {
    setLoading(true);
    try { setBody({ text: await fetchArtifact(a.file), state: "ok" }); }
    catch (e) {
      const msg = (e as Error).message;
      setBody({ text: msg, state: /not written yet/i.test(msg) ? "missing" : "error" });
    }
    setLoading(false);
  }, [a.file]);
  useEffect(() => { setBody(null); void load(); }, [load]);
  const canRaw = a.kind !== "diff" && body?.state === "ok" && !!body.text.trim();
  return (
    <Card>
      <CardHeader title="Artifacts">
        {loading && <Loader2 className="size-4 animate-spin text-muted-foreground" aria-label="Loading" />}
        {canRaw && <Button variant="ghost" size="sm" aria-pressed={raw} onClick={() => setRaw((r) => !r)}><Code />{raw ? "Formatted" : "Raw"}</Button>}
        <Button variant="ghost" size="icon-sm" onClick={() => void load()} aria-label="Reload"><RotateCw /></Button>
      </CardHeader>
      <div className="scrollbar-slim overflow-x-auto border-b border-border px-4 py-2 [scrollbar-width:none]">
        <Segmented value={a.key} onValueChange={onSel} items={ARTIFACTS.map(({ key, label }) => ({ value: key, label }))} />
      </div>
      {!body ? (
        <div className="flex h-40 items-center justify-center"><Loader2 className="size-5 animate-spin text-muted-foreground" /></div>
      ) : body.state === "missing" ? (
        <Empty icon={FileClock} title={`${a.label}: not written yet`} description={a.writer} />
      ) : body.state === "error" ? (
        <Empty icon={CircleAlert} title={`Couldn't load ${a.label.toLowerCase()}`} description={body.text}>
          <Button variant="outline" size="sm" onClick={() => void load()}>Retry</Button>
        </Empty>
      ) : !body.text.trim() || (a.kind !== "md" && a.kind !== "diff" && /^\s*\[\s*\]\s*$/.test(body.text)) ? (
        <Empty icon={a.kind === "diff" ? FileDiff : FileClock} title={a.kind === "diff" ? "No changes yet" : `${a.label} is empty`}
          description={a.kind === "diff" ? "Nothing differs from the run's base commit." : a.kind === "tokens" ? "This request named no contract tokens (routes, fields, identifiers to keep exact)." : undefined} />
      ) : raw && canRaw ? (
        <pre className="scrollbar-slim m-0 max-h-[640px] overflow-auto p-4 font-mono text-caption/5 break-words whitespace-pre-wrap">{pretty(body.text)}</pre>
      ) : (
        <div className="scrollbar-slim max-h-[640px] overflow-auto">
          <Rendered kind={a.kind} text={body.text} onOpenTask={onOpenTask} />
        </div>
      )}
    </Card>
  );
}

function pretty(text: string) {
  try { return JSON.stringify(JSON.parse(text), null, 2); } catch { return text; }
}

function Rendered({ kind, text, onOpenTask }: { kind: Kind; text: string; onOpenTask: (id: string) => void }) {
  if (kind === "md") return <div className="p-4 md:p-6"><Markdown text={text} /></div>;
  if (kind === "diff") return <DiffByFile text={text} />;
  let data: any;
  try { data = JSON.parse(text); } catch { return <pre className="m-0 p-4 font-mono text-caption whitespace-pre-wrap">{text}</pre>; }
  if (kind === "qa") return <QaReport r={data} />;
  if (kind === "compliance") return <ComplianceReport r={data} />;
  if (kind === "tasks") return <PlanList tasks={Array.isArray(data) ? data : data.tasks ?? []} onOpenTask={onOpenTask} />;
  return <Tokens tokens={Array.isArray(data) ? data : []} />;
}

// ---- building blocks ----------------------------------------------------------------------
function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[10rem_1fr] gap-3 px-4 py-2 text-label max-sm:grid-cols-1 max-sm:gap-0.5">
      <dt className="text-muted-foreground">{label}</dt><dd className="min-w-0 break-words">{children}</dd>
    </div>
  );
}
const None = () => <span className="text-faint-foreground">None</span>;
function Bullets({ items }: { items?: ReactNode[] }) {
  if (!items?.length) return <None />;
  return <ul className="flex flex-col gap-0.5">{items.map((x, i) => <li key={i}>{x}</li>)}</ul>;
}
const Mono = ({ children }: { children: ReactNode }) => <span className="font-mono text-caption">{children}</span>;
function Stat({ label, value, tone }: { label: string; value: ReactNode; tone?: "bad" | "ok" }) {
  return (
    <div className="flex flex-col">
      <span className="text-caption text-muted-foreground">{label}</span>
      <span className={cn("text-title font-semibold tabular-nums", tone === "bad" && "text-destructive", tone === "ok" && "text-success")}>{value}</span>
    </div>
  );
}

// ---- QA -----------------------------------------------------------------------------------
function QaReport({ r }: { r: any }) {
  const fix = String(r.builder_fix ?? "not needed");
  return (
    <div className="flex flex-col">
      <div className="flex flex-wrap items-center gap-2 px-4 pt-4">
        <Badge tone={r.skipped_reason ? "neutral" : fix === "rolled_back" ? "warn" : "ok"} dot>
          {r.skipped_reason ? "Skipped" : `Round ${r.round ?? 1} complete`}
        </Badge>
        {r.committed_sha && <Badge tone={r.pushed ? "ok" : "neutral"}>{r.pushed ? "Pushed" : "Not pushed"}</Badge>}
        {r.skipped_reason && <span className="text-label text-muted-foreground">{r.skipped_reason}</span>}
      </div>
      <div className="grid grid-cols-3 gap-4 px-4 py-4">
        <Stat label="Tests written" value={r.tests_written ?? 0} />
        <Stat label="Kept" value={r.tests_kept?.length ?? 0} tone={r.tests_kept?.length ? "ok" : undefined} />
        <Stat label="Dropped" value={r.tests_dropped?.length ?? 0} tone={r.tests_dropped?.length ? "bad" : undefined} />
      </div>
      <dl className="divide-y divide-border border-t border-border">
        <Row label="Builder fix">{sentence(fix)}</Row>
        <Row label="Commit">{r.committed_sha ? <Sha sha={r.committed_sha} len={10} pushed={!!r.pushed} className="text-caption" /> : <None />}</Row>
        <Row label="Triage">{r.triage ? <span className="whitespace-pre-wrap">{r.triage}</span> : <None />}</Row>
        <Row label="Files covered"><Bullets items={r.files?.map((f: string) => <Mono key={f}>{f}</Mono>)} /></Row>
        <Row label="Tests kept"><Bullets items={r.tests_kept?.map((t: string) => <Mono key={t}>{t}</Mono>)} /></Row>
        <Row label="Tests dropped">
          <Bullets items={r.tests_dropped?.map((t: { id: string; reason: string }) => <><Mono>{t.id}</Mono> <span className="text-muted-foreground">— {t.reason}</span></>)} />
        </Row>
        {!!r.notes?.length && <Row label="Notes"><Bullets items={r.notes} /></Row>}
      </dl>
    </div>
  );
}

// ---- Compliance ---------------------------------------------------------------------------
function ComplianceReport({ r }: { r: any }) {
  const findings: any[] = r.findings ?? [];
  const blockers = typeof r.blockers === "number" ? r.blockers : findings.filter((f) => f.severity === "BLOCKER").length;
  const ok = r.suite_ok !== false && !r.contracts_missing?.length && blockers === 0;
  return (
    <div className="flex flex-col">
      <div className="flex flex-wrap items-center gap-2 px-4 pt-4">
        <Badge tone={ok ? "ok" : "bad"} dot>{ok ? "Gate passed" : "Gate found problems"}</Badge>
        <Badge tone={r.pushed ? "ok" : "neutral"}>{r.pushed ? "Pushed" : "Not pushed"}</Badge>
        {r.head && <span className="text-label text-muted-foreground">at <Sha sha={r.head} pushed={!!r.pushed} className="text-caption" /></span>}
      </div>
      <div className="grid grid-cols-2 gap-4 px-4 py-4 sm:grid-cols-4">
        <Stat label="Tests passed" value={r.n_passed ?? 0} />
        <Stat label="Tests failed" value={r.n_failed ?? 0} tone={r.n_failed ? "bad" : undefined} />
        <Stat label="Regressions" value={r.regressions?.length ?? 0} tone={r.regressions?.length ? "bad" : undefined} />
        <Stat label="Blockers" value={blockers} tone={blockers ? "bad" : undefined} />
      </div>
      <dl className="divide-y divide-border border-t border-border">
        <Row label="Test suite">{r.suite_ok === false ? <span className="text-destructive">Failed</span> : "OK"}{r.suite_reasons?.length ? <span className="text-muted-foreground"> — {r.suite_reasons.join("; ")}</span> : null}</Row>
        <Row label="Regressions"><Bullets items={r.regressions?.map((t: string) => <Mono key={t}>{t}</Mono>)} /></Row>
        <Row label="Contracts">
          {!r.contracts_present?.length && !r.contracts_missing?.length ? <None /> : (
            <span className="flex flex-wrap gap-1">
              {r.contracts_missing?.map((t: string) => <Badge key={"m" + t} tone="bad" className="font-mono">{t} missing</Badge>)}
              {r.contracts_present?.map((t: string) => <Badge key={"p" + t} tone="ok" className="font-mono">{t}</Badge>)}
            </span>
          )}
        </Row>
        <Row label="Standards review">{sentence(String(r.llm_review ?? "not run"))}</Row>
        <Row label="Fix tasks">{r.fix_tasks?.length ? <Mono>{r.fix_tasks.join(", ")}</Mono> : <None />}</Row>
        {!!r.notes?.length && <Row label="Notes"><Bullets items={r.notes} /></Row>}
      </dl>
      <div className="border-t border-border">
        <div className="px-4 pt-3 pb-1 text-label font-medium">Findings <span className="text-muted-foreground tabular-nums">{findings.length}</span></div>
        {!findings.length ? <p className="px-4 pb-4 text-label text-muted-foreground">No findings.</p> : (
          <ul className="divide-y divide-border">
            {findings.map((f, i) => (
              <li key={i} className="flex flex-col gap-1 px-4 py-2.5 text-label">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone={f.severity === "BLOCKER" ? "bad" : "warn"}>{sentence(String(f.severity ?? "warning"))}</Badge>
                  {f.rule_id && <Mono>{f.rule_id}</Mono>}
                  {f.file && <span className="font-mono text-caption text-muted-foreground">{f.file}{f.line ? `:${f.line}` : ""}</span>}
                  {f.source && <span className="ml-auto text-caption text-faint-foreground">{f.source}</span>}
                </div>
                <p className="whitespace-pre-wrap">{f.message}</p>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

// ---- Plan and tokens ----------------------------------------------------------------------
function PlanList({ tasks, onOpenTask }: { tasks: Task[]; onOpenTask: (id: string) => void }) {
  return (
    <ul className="divide-y divide-border">
      {tasks.map((t) => (
        <li key={t.id}>
          <button type="button" onClick={() => onOpenTask(t.id)} className="flex w-full cursor-pointer flex-col gap-1 px-4 py-2.5 text-left outline-none hover:bg-surface-hover focus-visible:bg-surface-hover focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:ring-inset">
            <span className="flex min-w-0 items-center gap-2 text-body">
              <span className="w-12 shrink-0 font-mono text-caption text-muted-foreground">{t.id}</span>
              <TaskStatusIcon status={t.status} />
              <span className="min-w-0 flex-1 truncate font-medium">{t.title}</span>
              {t.kind && t.kind !== "feature" && <Badge tone="neutral">{sentence(t.kind)}</Badge>}
              {t.depends_on?.length ? <span className="hidden text-caption text-muted-foreground sm:inline">after {t.depends_on.join(", ")}</span> : null}
            </span>
            {!!t.target_files?.length && <span className="truncate pl-14 font-mono text-caption text-muted-foreground">{t.target_files.join(" · ")}</span>}
          </button>
        </li>
      ))}
    </ul>
  );
}

function Tokens({ tokens }: { tokens: ({ token: string; kind?: string; source?: string } | string)[] }) {
  const items = tokens.map((t) => (typeof t === "string" ? { token: t, kind: "token", source: "" } : t));
  const groups = new Map<string, typeof items>();
  for (const t of items) groups.set(t.kind || "token", [...(groups.get(t.kind || "token") ?? []), t]);
  return (
    <dl className="divide-y divide-border">
      {[...groups].map(([kind, ts]) => (
        <Row key={kind} label={sentence(kind)}>
          <span className="flex flex-wrap gap-1">
            {ts.map((t, i) => <Badge key={i} tone="neutral" className="font-mono" title={t.source ? `From the ${t.source}` : undefined}>{t.token}</Badge>)}
          </span>
        </Row>
      ))}
    </dl>
  );
}

// ---- Diff ---------------------------------------------------------------------------------
function splitDiff(text: string): { file: string; body: string }[] {
  const parts = text.split(/^(?=diff --git )/m).filter((p) => p.trim());
  return parts.map((p) => ({ file: /^diff --git a\/(.+?) b\/(.+)$/m.exec(p)?.[2] ?? "(changes)", body: p }));
}

function DiffByFile({ text }: { text: string }) {
  const stats = diffFiles(text);
  const parts = splitDiff(text);
  const big = parts.length > 6;
  const [open, setOpen] = useState<Set<string>>(() => new Set(big ? [] : parts.map((p) => p.file)));
  const toggle = (f: string) => setOpen((s) => { const n = new Set(s); if (n.has(f)) n.delete(f); else n.add(f); return n; });
  const add = stats.reduce((n, f) => n + f.add, 0), del = stats.reduce((n, f) => n + f.del, 0);
  return (
    <div className="flex flex-col">
      <div className="flex items-center gap-3 px-4 py-2.5 text-label">
        <span className="font-medium">{parts.length} {parts.length === 1 ? "file" : "files"} changed</span>
        <span className="text-success tabular-nums">+{add}</span><span className="text-destructive tabular-nums">−{del}</span>
        <span className="ml-auto flex gap-1">
          <Button variant="ghost" size="sm" onClick={() => setOpen(new Set(parts.map((p) => p.file)))}>Expand all</Button>
          <Button variant="ghost" size="sm" onClick={() => setOpen(new Set())}>Collapse all</Button>
        </span>
      </div>
      {parts.map((p) => {
        const s = stats.find((x) => x.file === p.file), isOpen = open.has(p.file);
        return (
          <section key={p.file} className="border-t border-border">
            <button type="button" onClick={() => toggle(p.file)} aria-expanded={isOpen}
              className="sticky top-0 z-10 flex w-full cursor-pointer items-center gap-2 bg-surface px-4 py-2 text-left font-mono text-caption outline-none hover:bg-surface-hover focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:ring-inset">
              <ChevronRight className={cn("size-3.5 shrink-0 text-muted-foreground transition-transform duration-150", isOpen && "rotate-90")} />
              <span className="min-w-0 flex-1 truncate">{p.file}</span>
              {s && <><span className="text-success tabular-nums">+{s.add}</span><span className="text-destructive tabular-nums">−{s.del}</span></>}
            </button>
            {isOpen && <DiffView text={p.body.split("\n").filter((l) => !/^(diff --git|index |--- |\+\+\+ )/.test(l)).join("\n")} className="pb-2" />}
          </section>
        );
      })}
    </div>
  );
}
