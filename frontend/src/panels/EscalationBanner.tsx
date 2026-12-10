import { useState } from "react";
import { MessageCircleWarning } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { fmtSecs } from "@/lib/format";
import { useNow, type ActiveEscalation } from "@/lib/useControlRoom";

export function EscalationBanner({ esc, onAnswer }: { esc: ActiveEscalation | null; onAnswer: (t: string) => Promise<void> }) {
  const now = useNow();
  const [text, setText] = useState("");
  const [msg, setMsg] = useState("");
  if (!esc) return null;
  const send = async (v: string) => {
    try { await onAnswer(v); setMsg("Answer sent."); setText(""); } catch (e) { setMsg("Could not answer: " + (e as Error).message); }
  };
  return (
    <Card className="animate-enter-fade gap-3 border-warning/40 bg-warning/5 p-4">
      <div className="flex items-center gap-2">
        <MessageCircleWarning className="size-4 text-warning" />
        <span className="text-body font-semibold">Needs an answer</span>
        <Badge tone="warn" className="ml-auto tabular-nums">Auto-applies in {fmtSecs(Math.max(0, (esc.deadline - now) / 1000))}</Badge>
      </div>
      <p className="text-body-lg">{esc.question}</p>
      <p className="text-label text-muted-foreground">Default if unanswered: <span className="font-medium text-foreground">{esc.proposed}</span></p>
      <div className="flex flex-wrap items-center gap-2">
        <Input value={text} onChange={(e) => setText(e.target.value)} placeholder="Your answer" className="min-w-56 flex-1"
          onKeyDown={(e) => { if (e.key === "Enter" && text.trim()) void send(text.trim()); }} />
        <Button disabled={!text.trim()} onClick={() => void send(text.trim())}>Answer</Button>
        <Button variant="outline" onClick={() => void send(esc.proposed)}>Use default</Button>
      </div>
      {msg && <p className="text-caption text-muted-foreground" role="status">{msg}</p>}
    </Card>
  );
}
