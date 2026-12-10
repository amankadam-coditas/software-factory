---
name: multica-style-ui
description: Build web/desktop product UI in the calm, dense, neutral style of the Multica app (zinc-neutral surfaces, compact 32px controls, role-named type scale, semantic tokens, subtle elevation, fast ease-out motion). Use when the user asks for UI "like Multica", a Linear-style task/issue/workspace app, a dashboard/app shell with sidebar, lists, boards, menus, dialogs, or wants to apply this design system to a React/Tailwind project.
---

# Multica-style product UI

A design language for **work tools** — issue trackers, agent consoles, admin dashboards — distilled from the Multica web/desktop app. The feel: quiet neutral chrome, one blue brand accent used sparingly, compact controls, crisp hairlines instead of heavy borders, soft layered surfaces, and motion that is fast and explains change.

## Default stack (ask if the project differs)

- React + TypeScript, **Tailwind CSS v4** (`@theme` tokens), `class-variance-authority`, `clsx` + `tailwind-merge` (`cn()`)
- Headless primitives: **Base UI** (`@base-ui/react`) or Radix / shadcn/ui — shadcn's "base-nova" style + `zinc` base colour is the closest starting point
- Icons: `lucide-react`, 16px (`size-4`) in body UI, stroke 2
- Motion: CSS transitions first; `motion/react` for presence/layout
- Fonts: **Inter** (UI), **Geist Mono** (code, ids), optional Source Serif for long-form

For a non-Tailwind stack, still use `references/tokens.css` — the `:root`/`.dark` custom properties are plain CSS; map class recipes to your own styling.

## Workflow

1. **Install tokens first.** Copy `references/tokens.css` into the app's global stylesheet (after `@import "tailwindcss"`). Toggle dark mode with a `.dark` class on `<html>`. Register the custom text sizes and radii with `tailwind-merge` (see `references/components.md` → `cn()`).
2. **Build the shell** from `references/layout.md`: app-shell frame → rounded page card → 48px header → content.
3. **Build components** from the recipes in `references/components.md`. Reuse a primitive rather than restyling at the call site.
4. **Add motion** per `references/motion.md`.
5. **Run the checklist** below before you call it done. Render both light and dark if you can (screenshot via a browser tool when available).

## Core principles (the "why" behind the look)

**Surfaces are layered, not boxed.**
`app-shell` (quiet outer frame, slightly grey) → `page-canvas` (where lists/boards live, near-white) → `surface` (bounded groups like cards, pure white) → `surface-raised` (menus/popovers). Separate layers with a 1px hairline (`border-border` / `ring-1 ring-page-border`) and the tokenised shadow for that layer — never stack thick borders and large shadows.

**Neutral first, brand rarely.**
Primary buttons are near-black (light) / near-white (dark), not blue. `brand` blue is reserved for: links, an "ON" state (active filter, selected toggle), focus of attention, and chart series 1. Status colours (`success`, `warning`, `destructive`, `info`, `priority-high`) appear as small icons, dots, and 10–20% tints — not big filled blocks.

**Compact and dense.**
Default control height 32px (`h-8`), small 28px, xs 24px. List rows 36px. Headers 48px (`h-12`). Body text 14px. Gaps of 4–10px (`gap-1`…`gap-2.5`). Padding inside panels `px-2`…`px-4`. Generous whitespace belongs only to empty states and onboarding.

**Type has roles, not sizes.** Only use these steps:

| Class | px / line | Use for |
|---|---|---|
| `text-micro` | 11/15 | counters, badges, timestamps, overline labels |
| `text-caption` | 12/16 | chips, shortcut hints, tooltips, helper text, ids |
| `text-label` | 13/18 | metadata rows, property panels, table headers, activity |
| `text-body` | 14/20 | **default UI text** |
| `text-body-lg` | 15/22 | dialog copy, onboarding prose |
| `text-title-sm` | 16/24 | panel headers, card & dialog titles |
| `text-title` | 18/28 | section headings |
| `text-title-lg` | 20/28 | large card titles |
| `text-display-sm` | 24/32 | page titles |
| `text-display` | 36/40 | hero numbers, empty-state headlines |

Weights: `font-medium` (500) for controls and titles, `font-semibold` (600) for panel headers; regular for everything else. Use `tabular-nums` for ids/counters. No `text-xs/sm/lg/xl` and no arbitrary `text-[13px]`.

**Three text tones, no alpha hacks.**
`text-foreground` (primary), `text-muted-foreground` (secondary — AA contrast on every surface), `text-faint-foreground` (non-text marks only: chevrons, separators, em-dash for empty cell, large empty-state icon). Never `text-muted-foreground/50`.

**Semantic tokens only.**
No raw palette classes (`bg-blue-500`, `text-zinc-400`), no `shadow-sm/md/lg`, no `ease-[cubic-bezier(..)]`, no `z-[999]`. Use: colour tokens; `shadow-surface | shadow-menu | shadow-floating | shadow-tooltip`; `ease-ui-out | ease-ui-in`; `z-sticky | z-chrome | z-overlay | z-popover`.

**Radius has roles.** Base `--radius: 0.5rem`. Buttons/inputs/popovers/tooltips `rounded-lg` (8px); small buttons & menu items `rounded-md` (6px); cards, dialogs, menus, page card `rounded-xl` (12px); avatars & label pills `rounded-full`. Never mix radii arbitrarily inside one component.

**Interaction states are consistent.**
Hover → `bg-surface-hover` (or `hover:bg-muted` for ghost); selected/pressed → `bg-surface-selected`; open trigger (`aria-expanded` / `data-popup-open`) looks like hover. Focus → `focus-visible:ring-3 ring-ring/50 border-ring` on controls, `focus-visible:outline-2 outline-solid outline-ring` on rows. Buttons press to `scale-[0.98]`. Disabled → `opacity-50 pointer-events-none`. Errors → `aria-invalid:border-destructive ring-destructive/20`.

**Tooltips are dark in both themes**, small (`text-caption`), and may contain a `Kbd` shortcut hint. Keyboard shortcuts are surfaced everywhere (`Kbd` in menus, tooltips, empty states).

**Motion is ≤200ms and explains change.** Enter with `ease-ui-out` 150ms, exit with `ease-ui-in` 100ms. Overlays fade + scale from 95%. Expand/collapse animates height. Always honour reduced motion. Details: `references/motion.md`.

**Copy is terse.** Sentence case everywhere. Descriptions and helper text are optional — add them only for non-obvious choices, constraints or consequences. Empty states: one short title, one line of description, one primary action.

## Pre-ship checklist

- [ ] Only tokenised colours, shadows, easings, z-layers; only the role type scale
- [ ] Surfaces follow shell → canvas → surface → raised; hairlines, not heavy borders
- [ ] Controls 24/28/32/36px; rows 36px; headers 48px
- [ ] Primary action neutral; brand blue used only for links/ON-state/attention
- [ ] Hover, selected, open, focus-visible, disabled, invalid states all present
- [ ] Muted text uses `text-muted-foreground`; marks use `text-faint-foreground`
- [ ] Light **and** dark mode checked; dark uses its own token values, not inverted alpha
- [ ] Motion ≤200ms, exit shorter than entry, `motion-reduce:` fallbacks present
- [ ] Loading uses delayed skeletons (`animate-skeleton`), numbers use `tabular-nums`
- [ ] Icon-only buttons have `aria-label` + tooltip; long text `truncate`s with tooltip

## Boundaries

- This skill reproduces a **visual style**, not the Multica product. Do not use the Multica name, logo, wordmark or brand graphics, and write components fresh rather than copying Multica source files — Multica's license restricts reuse of its UI code and branding.
- Do not hard-code product-specific concepts (issues, agents) unless the user's app has them; the patterns generalise to any list/board/detail app.

## References

- `references/tokens.css` — drop-in Tailwind v4 theme: colours (light/dark, OKLCH), type scale, radii, shadows, easing, z-layers, utilities
- `references/components.md` — class recipes: Button, Input, Badge, Card, Menu, Dialog, Tooltip, Kbd, Tabs, Empty, Skeleton, Avatar, status icons
- `references/layout.md` — app shell, sidebar/nav rows, page header, list rows, board, detail + property panel, settings page
- `references/motion.md` — durations, curves, springs, and per-interaction rules
