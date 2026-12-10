import type { ComponentProps } from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/cn";

export const buttonVariants = cva(
  "inline-flex shrink-0 items-center justify-center rounded-button border border-transparent bg-clip-padding text-body font-medium whitespace-nowrap select-none outline-none transition-[color,background-color,border-color,box-shadow,scale] duration-100 ease-ui-out focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 active:scale-[0.98] motion-reduce:transition-none disabled:pointer-events-none disabled:opacity-50 aria-invalid:border-destructive aria-invalid:ring-3 aria-invalid:ring-destructive/20 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
  {
    variants: {
      variant: {
        default: "bg-primary text-primary-foreground hover:bg-primary/90 active:bg-primary/80",
        outline: "border-border bg-background hover:bg-muted hover:text-foreground active:bg-surface-selected aria-expanded:bg-muted dark:border-input dark:bg-input/30 dark:hover:bg-input/50",
        secondary: "bg-secondary text-secondary-foreground hover:bg-secondary/80 active:bg-secondary/65",
        ghost: "hover:bg-muted hover:text-foreground active:bg-surface-selected aria-expanded:bg-muted dark:hover:bg-muted/50",
        brand: "border-brand bg-brand text-brand-foreground hover:bg-brand/90 active:bg-brand/85",
        brandSubtle: "border-brand/28 bg-brand/7 text-foreground hover:bg-brand/12 active:bg-brand/16 dark:border-brand/45 dark:bg-brand/12 dark:hover:bg-brand/18",
        destructive: "bg-destructive/10 text-destructive hover:bg-destructive/20 active:bg-destructive/25 dark:bg-destructive/20 dark:hover:bg-destructive/30",
        link: "text-primary underline-offset-4 hover:underline",
      },
      size: {
        xs: "h-6 gap-1 rounded-button-sm px-2 text-caption [&_svg:not([class*='size-'])]:size-3.5",
        sm: "h-7 gap-1 rounded-button-sm px-2.5 text-label",
        default: "h-8 gap-1.5 px-2.5",
        lg: "h-9 gap-1.5 px-2.5",
        icon: "size-8",
        "icon-xs": "size-6 rounded-button-sm [&_svg:not([class*='size-'])]:size-3",
        "icon-sm": "size-7 rounded-button-sm",
        "icon-lg": "size-9",
      },
    },
    defaultVariants: { variant: "default", size: "default" },
  },
);

export function Button({ className, variant, size, type = "button", ...props }:
  ComponentProps<"button"> & VariantProps<typeof buttonVariants>) {
  return <button data-slot="button" type={type} className={cn(buttonVariants({ variant, size }), className)} {...props} />;
}
