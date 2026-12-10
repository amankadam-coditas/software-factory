import { SquareTerminal } from "lucide-react";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/cn";
import type { Harness } from "@/lib/types";

// The server only drives OpenCode today; an older server that omits `harness` still gets a label.
const FALLBACK: Harness = { name: "OpenCode" };

export function harnessText(h?: Harness) {
  const x = h ?? FALLBACK;
  return x.version ? `${x.name} ${x.version}` : x.name;
}

export function harnessDetail(h?: Harness) {
  const x = h ?? FALLBACK;
  const parts = ["Coding harness"];
  if (x.version) parts.push(x.version_source === "detected" ? "version detected" : "version pinned");
  if (x.custom_bin) parts.push("custom binary (OPENCODE_BIN)");
  if (x.model) parts.push(`model ${x.model}${x.fallbacks ? ` +${x.fallbacks} fallback${x.fallbacks > 1 ? "s" : ""}` : ""}`);
  return parts.join(" · ");
}

/** Outline pill naming the coding harness the agents run in. */
export function HarnessChip({ harness, className }: { harness?: Harness; className?: string }) {
  return (
    <Tip label={harnessDetail(harness)}>
      <span tabIndex={0} aria-label={`Coding harness: ${harnessText(harness)}`}
        className={cn("inline-flex h-6 max-w-56 shrink-0 cursor-default items-center gap-1.5 rounded-full border border-border bg-surface px-2 text-caption font-medium text-foreground outline-none focus-visible:ring-3 focus-visible:ring-ring/50", className)}>
        <SquareTerminal className="size-3.5 shrink-0 text-muted-foreground" />
        <span className="truncate">{harnessText(harness)}</span>
        {harness?.custom_bin && <span className="size-1.5 shrink-0 rounded-full bg-warning" aria-hidden />}
      </span>
    </Tip>
  );
}
