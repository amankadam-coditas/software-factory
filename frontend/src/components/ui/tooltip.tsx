import type { ReactElement, ReactNode } from "react";
import { Tooltip as T } from "@base-ui/react/tooltip";

export const TooltipProvider = ({ children }: { children: ReactNode }) =>
  <T.Provider delay={500} closeDelay={0}>{children}</T.Provider>;

/** Dark tooltip in both themes; `shortcut` renders a Kbd hint. */
export function Tip({ label, shortcut, children }: { label: string; shortcut?: string; children: ReactElement }) {
  return (
    <T.Root>
      <T.Trigger render={children} />
      <T.Portal>
        <T.Positioner sideOffset={6} className="z-popover">
          <T.Popup className="dark inline-flex max-w-xs items-center gap-1.5 rounded-tooltip bg-tooltip px-2.5 py-1 text-caption text-white shadow-tooltip transition-[opacity,scale] duration-100 ease-ui-out data-ending-style:opacity-0 data-starting-style:scale-95 data-starting-style:opacity-0 motion-reduce:transition-none">
            {label}
            {shortcut && <kbd className="rounded-sm border border-white/12 bg-white/10 px-1 text-micro leading-4 text-white/80">{shortcut}</kbd>}
          </T.Popup>
        </T.Positioner>
      </T.Portal>
    </T.Root>
  );
}
