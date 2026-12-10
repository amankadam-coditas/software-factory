import { cn } from "@/lib/cn";

/** Unified diff, coloured by line. Text only: never rendered as HTML. */
export function DiffView({ text, className }: { text: string; className?: string }) {
  const lines = text.replace(/\n$/, "").split("\n");
  return (
    <pre className={cn("scrollbar-slim m-0 overflow-auto font-mono text-caption/5", className)}>
      {lines.map((l, i) => {
        const tone =
          l.startsWith("diff --git") ? "mt-2 border-t border-border bg-muted/60 pt-1 font-semibold text-foreground first:mt-0 first:border-t-0" :
          l.startsWith("+++") || l.startsWith("---") || l.startsWith("index ") || l.startsWith("new file") || l.startsWith("deleted file") ? "text-muted-foreground" :
          l.startsWith("@@") ? "text-brand" :
          l.startsWith("+") ? "bg-success/10 text-success" :
          l.startsWith("-") ? "bg-destructive/8 text-destructive" : "text-foreground";
        return <div key={i} className={cn("min-h-5 px-4 break-all whitespace-pre-wrap", tone)}>{l || " "}</div>;
      })}
    </pre>
  );
}

/** Files touched by a unified diff, with added/removed line counts. */
export function diffFiles(text: string): { file: string; add: number; del: number }[] {
  const out: { file: string; add: number; del: number }[] = [];
  let cur: { file: string; add: number; del: number } | null = null;
  for (const l of text.split("\n")) {
    const m = /^diff --git a\/(.+?) b\/(.+)$/.exec(l);
    if (m) { cur = { file: m[2], add: 0, del: 0 }; out.push(cur); continue; }
    if (!cur || l.startsWith("+++") || l.startsWith("---")) continue;
    if (l.startsWith("+")) cur.add++;
    else if (l.startsWith("-")) cur.del++;
  }
  return out;
}
