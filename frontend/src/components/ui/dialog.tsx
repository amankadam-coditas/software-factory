import type { ReactNode } from "react";
import { Dialog as D } from "@base-ui/react/dialog";
import { X } from "lucide-react";
import { Button } from "./button";
import { cn } from "@/lib/cn";

export function Dialog({ open, onOpenChange, title, description, children, footer, className }: {
  open: boolean; onOpenChange: (o: boolean) => void; title: string; description?: string;
  children: ReactNode; footer?: ReactNode; className?: string;
}) {
  return (
    <D.Root open={open} onOpenChange={onOpenChange}>
      <D.Portal>
        <D.Backdrop className="fixed inset-0 z-overlay bg-backdrop-scrim transition-opacity duration-150 ease-ui-out data-ending-style:opacity-0 data-ending-style:duration-100 data-starting-style:opacity-0 motion-reduce:transition-none" />
        <D.Popup className={cn("fixed top-1/2 left-1/2 z-overlay flex max-h-[calc(100dvh-2rem)] w-full max-w-[calc(100%-2rem)] -translate-1/2 flex-col gap-4 rounded-dialog bg-surface-raised p-4 text-body shadow-floating ring-1 ring-floating-border transition-[opacity,scale] duration-150 ease-ui-out data-ending-style:scale-95 data-ending-style:opacity-0 data-ending-style:duration-100 data-ending-style:ease-ui-in data-starting-style:scale-95 data-starting-style:opacity-0 sm:max-w-lg motion-reduce:transition-none", className)}>
          <div className="flex flex-col gap-1.5 pr-8">
            <D.Title className="text-title-sm leading-none font-medium">{title}</D.Title>
            {description && <D.Description className="text-body text-muted-foreground">{description}</D.Description>}
          </div>
          <D.Close render={<Button variant="ghost" size="icon-sm" aria-label="Close" className="absolute top-3 right-3" />}><X /></D.Close>
          <div className="min-h-0 overflow-y-auto scrollbar-slim">{children}</div>
          {footer && <div className="-mx-4 -mb-4 flex justify-end gap-2 rounded-b-dialog border-t border-surface-border bg-surface-hover/70 p-4">{footer}</div>}
        </D.Popup>
      </D.Portal>
    </D.Root>
  );
}
