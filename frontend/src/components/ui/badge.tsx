import type { ComponentProps } from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/cn";

const badgeVariants = cva(
  "inline-flex h-5 w-fit shrink-0 items-center gap-1 rounded-full border border-transparent px-2 py-0.5 text-caption font-medium whitespace-nowrap [&>svg]:size-3!",
  {
    variants: {
      tone: {
        neutral: "bg-secondary text-secondary-foreground",
        ok: "bg-success/10 text-success",
        warn: "bg-warning/15 text-warning",
        bad: "bg-destructive/10 text-destructive",
        info: "bg-brand/10 text-brand",
        outline: "border-border text-foreground",
      },
    },
    defaultVariants: { tone: "neutral" },
  },
);

export function Badge({ className, tone, dot, children, ...props }:
  ComponentProps<"span"> & VariantProps<typeof badgeVariants> & { dot?: boolean }) {
  return (
    <span data-slot="badge" className={cn(badgeVariants({ tone }), className)} {...props}>
      {dot && <span aria-hidden className={cn("size-1.5 rounded-full bg-current", tone === "info" && "animate-pulse")} />}
      {children}
    </span>
  );
}
