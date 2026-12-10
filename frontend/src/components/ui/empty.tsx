import type { ReactNode } from "react";
import type { LucideIcon } from "lucide-react";

export function Empty({ icon: Icon, title, description, children }: { icon: LucideIcon; title: string; description?: string; children?: ReactNode }) {
  return (
    <div data-slot="empty" className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center text-balance">
      <div className="mb-1 flex size-8 items-center justify-center rounded-lg bg-muted text-foreground"><Icon className="size-4" /></div>
      <div className="text-body font-medium tracking-tight">{title}</div>
      {description && <p className="max-w-sm text-body/relaxed text-muted-foreground">{description}</p>}
      {children && <div className="flex gap-2">{children}</div>}
    </div>
  );
}
