import type { ComponentProps } from "react";
import { cn } from "@/lib/cn";

export function Card({ className, ...props }: ComponentProps<"section">) {
  return <section data-slot="card" className={cn("flex min-w-0 flex-col overflow-hidden rounded-card border border-surface-border bg-surface text-body text-surface-foreground shadow-surface", className)} {...props} />;
}
export function CardHeader({ className, title, count, children, ...props }: Omit<ComponentProps<"header">, "title"> & { title: string; count?: number }) {
  return (
    <header data-slot="card-header" className={cn("flex h-11 shrink-0 items-center gap-2 border-b border-border px-4", className)} {...props}>
      <h2 className="text-body font-semibold">{title}</h2>
      {count != null && <span className="text-micro tabular-nums text-muted-foreground">{count}</span>}
      <div className="ml-auto flex items-center gap-1.5">{children}</div>
    </header>
  );
}
export const CardContent = ({ className, ...props }: ComponentProps<"div">) =>
  <div data-slot="card-content" className={cn("p-4", className)} {...props} />;
export const CardFooter = ({ className, ...props }: ComponentProps<"div">) =>
  <div data-slot="card-footer" className={cn("flex items-center gap-2 border-t border-surface-border bg-surface-hover/70 p-3", className)} {...props} />;
