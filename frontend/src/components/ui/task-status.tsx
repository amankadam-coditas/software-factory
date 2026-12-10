import { AlertCircle, CheckCircle2, Circle, CircleDashed, CircleSlash, Loader2, RotateCcw } from "lucide-react";
import { cn } from "@/lib/cn";

/** Status glyph in a fixed 22px column so rows align. */
export function TaskStatusIcon({ status }: { status: string }) {
  const c = "size-4";
  const icon =
    status === "DONE" ? <CheckCircle2 className={cn(c, "text-status-done")} /> :
    status === "RUNNING" || status === "VERIFYING" ? <Loader2 className={cn(c, "animate-spin text-status-in-progress")} /> :
    status === "FAILED" ? <AlertCircle className={cn(c, "text-status-blocked")} /> :
    status === "NEEDS_REPLAN" ? <RotateCcw className={cn(c, "text-warning")} /> :
    status === "CANCELLED" || status === "SKIPPED" ? <CircleSlash className={cn(c, "text-status-cancelled")} /> :
    status === "PENDING" ? <Circle className={cn(c, "text-status-todo")} /> :
    <CircleDashed className={cn(c, "text-status-backlog")} />;
  return <span className="inline-flex w-[22px] shrink-0 items-center">{icon}</span>;
}
