import type { ComponentProps } from "react";
import { cn } from "@/lib/cn";

export const Kbd = ({ className, ...props }: ComponentProps<"kbd">) =>
  <kbd data-slot="kbd" className={cn("pointer-events-none inline-flex h-5 min-w-5 items-center justify-center gap-0.5 rounded-sm border border-input bg-card px-1 font-sans text-micro font-medium leading-none tracking-[-0.01em] text-muted-foreground shadow-[0_1px_0_0_var(--input)] select-none dark:border-white/12 dark:bg-surface-raised", className)} {...props} />;
