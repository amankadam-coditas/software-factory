import type { ReactNode } from "react";
import { Dialog as D } from "@base-ui/react/dialog";
import { X } from "lucide-react";
import { Button } from "./button";
import { cn } from "@/lib/cn";

/** Right-hand side panel on the Dialog primitive: focus trap, Esc and outside click close it. */
export function Sheet({ open, onOpenChange, title, header, children, className }: {
  open: boolean; onOpenChange: (o: boolean) => void; title: string; header?: ReactNode; children: ReactNode; className?: string;
}) {
  return (
    <D.Root open={open} onOpenChange={onOpenChange}>
      <D.Portal>
        <D.Backdrop className="fixed inset-0 z-overlay bg-backdrop-scrim transition-opacity duration-200 ease-ui-out data-ending-style:opacity-0 data-ending-style:duration-150 data-starting-style:opacity-0 motion-reduce:transition-none" />
        <D.Popup className={cn("fixed inset-y-0 right-0 z-overlay flex w-full flex-col bg-surface-raised text-body shadow-floating ring-1 ring-floating-border outline-none transition-transform duration-200 ease-ui-out data-ending-style:translate-x-full data-ending-style:duration-150 data-ending-style:ease-ui-in data-starting-style:translate-x-full sm:max-w-2xl motion-reduce:transition-none", className)}>
          <div className="flex shrink-0 items-start gap-2 border-b border-border p-4 pr-12">
            <div className="min-w-0 flex-1">
              <D.Title className="text-title-sm font-medium break-words">{title}</D.Title>
              {header}
            </div>
          </div>
          <D.Close render={<Button variant="ghost" size="icon-sm" aria-label="Close" className="absolute top-3.5 right-3" />}><X /></D.Close>
          <div className="scrollbar-slim min-h-0 flex-1 overflow-y-auto">{children}</div>
        </D.Popup>
      </D.Portal>
    </D.Root>
  );
}
