import { useState } from "react";
import { FileText, Loader2 } from "lucide-react";
import { Card, CardHeader } from "@/components/ui/card";
import { Empty } from "@/components/ui/empty";
import { Segmented } from "@/components/ui/tabs";
import { fetchArtifact } from "@/lib/api";

const ARTIFACTS = [["spec", "Spec", "INCEPTION_SPEC.md"], ["assumptions", "Assumptions", "ASSUMPTIONS.md"], ["qa", "QA report", "QA_REPORT.json"],
  ["compliance", "Compliance", "COMPLIANCE_REPORT.json"], ["diff", "Diff", "@diff"]] as const;

export function ArtifactsCard() {
  const [sel, setSel] = useState<string>("");
  const [body, setBody] = useState<{ text: string; err?: boolean } | null>(null);
  const [loading, setLoading] = useState(false);
  const pick = async (key: string) => {
    setSel(key); setLoading(true);
    const [, label, name] = ARTIFACTS.find((a) => a[0] === key)!;
    try { setBody({ text: (await fetchArtifact(name)) || "(empty)" }); }
    catch (e) { setBody({ text: `${label}: ${(e as Error).message}`, err: true }); }
    setLoading(false);
  };
  return (
    <Card>
      <CardHeader title="Artifacts">
        <Segmented value={sel || "none"} onValueChange={(v) => void pick(v)}
          items={ARTIFACTS.map(([value, label]) => ({ value, label })) as { value: string; label: string }[]} />
      </CardHeader>
      {!body && !loading ? (
        <Empty icon={FileText} title="Pick an artifact" description="Spec, assumptions, QA and compliance reports, or the current diff." />
      ) : (
        <div className="relative">
          {loading && <Loader2 className="absolute top-4 right-4 size-4 animate-spin text-muted-foreground" />}
          <pre className={`scrollbar-slim m-0 max-h-[560px] overflow-auto p-4 font-mono text-caption/5 break-words whitespace-pre-wrap ${body?.err ? "text-destructive" : "text-foreground"}`}>{body?.text}</pre>
        </div>
      )}
    </Card>
  );
}
