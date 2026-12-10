import type { ReactNode } from "react";
import { Tabs as T } from "@base-ui/react/tabs";

/** Segmented control with one moving indicator. */
export function Segmented<V extends string>({ value, onValueChange, items, children }: {
  value: V; onValueChange: (v: V) => void; items: { value: V; label: string }[]; children?: ReactNode;
}) {
  return (
    <T.Root value={value} onValueChange={(v) => onValueChange(v as V)}>
      <T.List className="relative inline-flex h-8 items-center gap-0.5 rounded-lg bg-muted p-0.5">
        {items.map((i) => (
          <T.Tab key={i.value} value={i.value} className="relative z-10 inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md px-2.5 text-label font-medium text-muted-foreground outline-none transition-colors hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring/50 data-[selected]:text-foreground">
            {i.label}
          </T.Tab>
        ))}
        <T.Indicator className="absolute top-(--active-tab-top) left-(--active-tab-left) h-(--active-tab-height) w-(--active-tab-width) rounded-md bg-surface shadow-surface ring-1 ring-surface-border transition-[left,width] duration-200 ease-ui-out motion-reduce:transition-none" />
      </T.List>
      {children}
    </T.Root>
  );
}
