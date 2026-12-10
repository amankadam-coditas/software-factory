import type { ComponentProps } from "react";
import { cn } from "@/lib/cn";
export const Skeleton = ({ className, ...props }: ComponentProps<"div">) =>
  <div data-slot="skeleton" className={cn("animate-skeleton rounded-md bg-muted", className)} {...props} />;
