import type { ComponentProps } from "react";
import { cn } from "@/lib/cn";

const field = "w-full min-w-0 rounded-input border border-input bg-transparent px-2.5 py-1 text-body outline-none transition-colors placeholder:text-muted-foreground hover:border-ring/70 focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:bg-input/50 disabled:opacity-50 aria-invalid:border-destructive aria-invalid:ring-3 aria-invalid:ring-destructive/20 dark:bg-input/30";

export const Input = ({ className, ...props }: ComponentProps<"input">) =>
  <input data-slot="input" className={cn(field, "h-8", className)} {...props} />;
export const Textarea = ({ className, ...props }: ComponentProps<"textarea">) =>
  <textarea data-slot="textarea" className={cn(field, "min-h-20 resize-y py-1.5", className)} {...props} />;
export const Label = ({ className, ...props }: ComponentProps<"label">) =>
  <label data-slot="label" className={cn("text-label font-medium", className)} {...props} />;
