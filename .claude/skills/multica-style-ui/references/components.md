# Component recipes

Class strings for the core primitives. Wrap them in your headless library of choice (Base UI, Radix/shadcn). Put variants in `cva`; always add `data-slot="<name>"` so parents can target children (`has-data-[slot=kbd]:…`).

## `cn()` with the custom scale

`tailwind-merge` doesn't know role-named sizes and will drop `text-body` when merged with `text-muted-foreground`. Register them:

```ts
import { clsx, type ClassValue } from "clsx";
import { extendTailwindMerge } from "tailwind-merge";

const twMerge = extendTailwindMerge({
  extend: {
    theme: {
      radius: ["page", "card", "menu", "menu-item", "popover", "dialog", "tooltip", "input", "button", "button-sm", "nav-item"],
    },
    classGroups: {
      "font-size": [{ text: ["micro", "caption", "label", "body", "body-lg", "title-sm", "title", "title-lg", "display-sm", "display"] }],
      shadow: [{ shadow: ["surface", "page", "menu", "floating", "tooltip"] }],
    },
  },
});
export const cn = (...inputs: ClassValue[]) => twMerge(clsx(inputs));
```

## Button

```ts
const buttonVariants = cva(
  "inline-flex shrink-0 items-center justify-center rounded-button border border-transparent bg-clip-padding text-body font-medium whitespace-nowrap select-none outline-none transition-[color,background-color,border-color,box-shadow,scale] duration-100 ease-ui-out focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 active:not-aria-[haspopup]:scale-[0.98] motion-reduce:transition-none disabled:pointer-events-none disabled:opacity-50 aria-invalid:border-destructive aria-invalid:ring-3 aria-invalid:ring-destructive/20 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
  {
    variants: {
      variant: {
        default: "bg-primary text-primary-foreground hover:bg-primary/90 active:bg-primary/80",
        outline: "border-border bg-background hover:bg-muted hover:text-foreground active:bg-surface-selected aria-expanded:bg-muted dark:border-input dark:bg-input/30 dark:hover:bg-input/50",
        secondary: "bg-secondary text-secondary-foreground hover:bg-secondary/80 active:bg-secondary/65",
        ghost: "hover:bg-muted hover:text-foreground active:bg-surface-selected aria-expanded:bg-muted dark:hover:bg-muted/50",
        // ON state: active filter, selected toggle. Self-contained; do not layer on `outline`.
        brand: "border-brand bg-brand text-brand-foreground hover:bg-brand/90 active:bg-brand/85 aria-expanded:bg-brand/90",
        // "Activity here" tint — present but not loud.
        brandSubtle: "border-brand/28 bg-brand/7 text-foreground hover:bg-brand/12 active:bg-brand/16 dark:border-brand/45 dark:bg-brand/12 dark:hover:bg-brand/18",
        // Destructive is a tint, not a red slab.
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
```

Usage rules: one `default` (neutral filled) button per view region; header actions are `ghost` `icon-sm` with a tooltip; dialog footers are `outline` Cancel + `default` confirm, right-aligned.

## Input / Textarea / Select trigger

```
h-8 w-full min-w-0 rounded-input border border-input bg-transparent px-2.5 py-1 text-body outline-none transition-colors placeholder:text-muted-foreground hover:border-ring/70 focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:bg-input/50 disabled:opacity-50 aria-invalid:border-destructive aria-invalid:ring-3 aria-invalid:ring-destructive/20 dark:bg-input/30
```

Use `text-title-sm md:text-body` on mobile inputs to stop iOS zoom. Labels: `text-label font-medium`; helper text: `text-caption text-muted-foreground`; error text `text-caption text-destructive`. Field stack: `flex flex-col gap-1.5`; form stack `gap-4`.

## Badge / chip

```
inline-flex h-5 w-fit shrink-0 items-center gap-1 rounded-full border border-transparent px-2 py-0.5 text-caption font-medium whitespace-nowrap [&>svg]:size-3!
```
Variants: `secondary` `bg-secondary text-secondary-foreground`; `outline` `border-border text-foreground`; `destructive` `bg-destructive/10 text-destructive`. Status tints: `bg-success/10 text-success`, `bg-warning/15 text-warning` etc. Counters: `text-micro tabular-nums text-muted-foreground`.

Property chips inside rows (assignee, project, label): `inline-flex h-6 items-center gap-1 rounded-sm px-1.5 text-caption text-muted-foreground hover:bg-surface-selected hover:text-foreground data-popup-open:bg-surface-selected`.

## Card

```
Card:        flex flex-col gap-4 overflow-hidden rounded-card border border-surface-border bg-surface py-4 text-body text-surface-foreground shadow-surface
CardHeader:  grid auto-rows-min gap-1 px-4  (title + action in grid-cols-[1fr_auto])
CardTitle:   text-title-sm font-medium leading-snug
CardDesc:    text-body text-muted-foreground
CardContent: px-4
CardFooter:  flex items-center border-t border-surface-border bg-surface-hover/70 p-4
```
Compact card (`size="sm"`): `gap-3 py-3 rounded-lg`, padding `px-3`, title `text-body`.

## Dropdown / context menu / popover

```
Content: z-popover min-w-32 max-h-(--available-height) overflow-y-auto rounded-menu bg-surface-raised p-1.5 text-popover-foreground shadow-menu ring-1 ring-floating-border outline-none origin-(--transform-origin)
         transition-[opacity,scale,translate] duration-150 ease-ui-out data-ending-style:duration-100 data-ending-style:ease-ui-in
         data-starting-style:opacity-0 data-starting-style:scale-95 data-ending-style:opacity-0 data-ending-style:scale-95 motion-reduce:transition-none
Label:   px-2 py-1 text-caption font-medium text-muted-foreground
Item:    relative flex cursor-default items-center gap-2 rounded-menu-item px-2 py-1.5 text-body outline-hidden select-none transition-colors focus:bg-accent focus:text-accent-foreground active:bg-surface-selected data-disabled:opacity-50 [&_svg:not([class*='size-'])]:size-4
Destructive item: text-destructive focus:bg-destructive/10
Separator: -mx-1.5 my-1.5 h-px bg-border
Shortcut:  ml-auto  → render a <Kbd>
Submenu chevron: ml-auto, ChevronRight size-4 text-faint-foreground
```
Menus sit 4–6px from the trigger (`sideOffset={6}`). Popovers (non-menu panels) use `rounded-popover` and the same shadow/ring.

## Dialog / Sheet / AlertDialog

```
Backdrop: fixed inset-0 z-overlay bg-backdrop-scrim  (fade 150ms in / 100ms out)
Popup:    fixed top-1/2 left-1/2 -translate-1/2 z-overlay w-full max-w-[calc(100%-2rem)] sm:max-w-md max-h-[calc(100dvh-2rem)] flex flex-col gap-4 rounded-dialog bg-surface-raised p-4 text-body shadow-floating ring-1 ring-floating-border
          enter: fade + zoom-in-95, 150ms ease-ui-out; exit: 100ms ease-ui-in
Header:   flex flex-col gap-2
Title:    text-title-sm font-medium leading-none
Desc:     text-body text-muted-foreground
Footer:   -mx-4 -mb-4 flex flex-col-reverse gap-2 rounded-b-dialog border-t border-surface-border bg-surface-hover/70 p-4 sm:flex-row sm:justify-end
```
Sheets slide in from their edge with `shadow-floating`, full height, `w-[400px]` typical. Long dialog bodies scroll internally (`min-h-0 overflow-y-auto scrollbar-slim`) so the footer stays visible.

## Tooltip (dark in both themes)

```
z-popover inline-flex max-w-xs items-center gap-1.5 rounded-tooltip bg-tooltip px-2.5 py-1 text-caption text-white shadow-tooltip
enter: fade-in + zoom-in-95, 100ms; zero duration when moving between adjacent triggers
```
Open delay ~500ms, then instant for neighbours. Content: a short label plus optional `<Kbd>`.

## Kbd

```
pointer-events-none inline-flex h-5 min-w-5 items-center justify-center gap-0.5 rounded-sm border border-input bg-card px-1 font-sans text-micro font-medium leading-none tracking-[-0.01em] text-muted-foreground shadow-[0_1px_0_0_var(--input)] select-none
dark:border-white/12 dark:bg-surface-raised
```
Inside a tooltip, use `dark` styles. Render platform glyphs (⌘ ⇧ ⌥ ↵) not words.

## Tabs / segmented control

```
List:     relative inline-flex h-8 items-center gap-0.5 rounded-lg bg-muted p-0.5
Trigger:  relative z-10 inline-flex h-7 items-center gap-1.5 rounded-md px-2.5 text-label font-medium text-muted-foreground transition-colors hover:text-foreground data-[selected]:text-foreground
Indicator (one element that moves): absolute rounded-md bg-surface shadow-surface ring-1 ring-surface-border  — animate left/width 200ms ease-ui-out (or spring stiffness 500, damping 38)
```
Underline tabs (page-level): `border-b border-border`, triggers `h-10 text-body`, indicator `h-0.5 bg-foreground` bottom.

## Switch / Checkbox

- Switch: track `h-[18px] w-8 rounded-full bg-input data-checked:bg-primary`; thumb `size-3.5 rounded-full bg-background`, translate 14px, `transition-[translate] duration-150 ease-ui-out`.
- Checkbox: `size-4 rounded-[4px] border border-input bg-background data-checked:bg-primary data-checked:border-primary text-primary-foreground`, Check icon `size-3`.

## Avatar

`size-6` in rows, `size-5` in chips, `size-8` in headers. `rounded-full bg-muted text-micro font-medium text-muted-foreground` fallback initials. Agents/bots may use `rounded-md` to distinguish them from people. Stacks: `-space-x-1.5` with `ring-2 ring-background`.

## Empty state

```
Wrapper:     flex flex-1 flex-col items-center justify-center gap-4 p-6 text-center text-balance
Media(icon): mb-2 flex size-8 items-center justify-center rounded-lg bg-muted text-foreground [&_svg]:size-4
   or large glyph: size-10 text-faint-foreground
Title:       text-body font-medium tracking-tight
Description: max-w-sm text-body/relaxed text-muted-foreground
Actions:     flex gap-2 → one default button (+ optional Kbd hint)
```

## Skeleton & spinner

- Skeleton: `animate-skeleton rounded-md bg-muted`, shaped like the real content (row-height bars, `h-4 w-32`). Never show a full-page spinner for list loads.
- Spinner: `Loader2` `size-4 text-muted-foreground animate-spin` (rotate an HTML wrapper for long-running spinners — SVG transform animations aren't composited in Chromium).

## Status & priority icons

Small 14–16px glyphs inside a fixed `w-[22px]` column so rows align:
- Status: circle outline (`text-status-todo`), dashed circle (backlog), half-filled circle (`text-status-in-progress`), filled circle with eye/check (`in-review`/`done`), X circle (cancelled), alert (blocked).
- Priority: 3 ascending bars, filled count = level, `text-faint-foreground` for unfilled; urgent = filled square with `!` in `text-destructive`.

## Toast (sonner)

`rounded-lg bg-surface-raised ring-1 ring-floating-border shadow-menu text-body p-3`, bottom-right, icon tinted by status, optional action as `outline` `xs` button. Undo actions appear in the toast, not a dialog.

## Data table

Header row `h-8 text-label font-medium text-muted-foreground border-b border-border`; body rows `h-9 text-body border-b border-border/60 hover:bg-surface-hover`; numeric cells right-aligned `tabular-nums`; empty cell `—` in `text-faint-foreground`.
