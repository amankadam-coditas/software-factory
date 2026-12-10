# Layout patterns

## App shell (desktop ≥ md)

```
┌──────────────────────────────────────────────────────────────┐ bg-app-shell (quiet grey frame)
│ ┌────┐ ┌─────────────────────────────────────────────────────┐│
│ │rail│ │ panel 280px │ page header h-12 border-b            ││ ← page card: bg-page-canvas
│ │ 64 │ │  (nav)      │─────────────────────────────────────── ││   rounded-page ring-1
│ │ px │ │             │ toolbar (filters / view switch) h-10  ││   ring-page-border shadow-page
│ │    │ │             │ content (list / board / detail)       ││   mt-2 mr-2
│ └────┘ └─────────────────────────────────────────────────────┘│
│        bottom bar (optional) h-10                              │
└──────────────────────────────────────────────────────────────┘
```

```tsx
<div className="flex h-svh bg-app-shell">
  <AppRail className="hidden md:flex" />
  <div className="flex min-w-0 flex-1 flex-col">
    <main className="relative flex min-h-0 min-w-0 flex-1 overflow-hidden bg-page-canvas md:mt-2 md:mr-2 md:mb-2 md:rounded-page md:shadow-page md:ring-1 md:ring-page-border">
      <aside className="flex h-full w-[280px] shrink-0 flex-col border-r">{/* panel */}</aside>
      <section className="relative flex min-w-0 flex-1 flex-col overflow-hidden">{children}</section>
    </main>
  </div>
</div>
```

- The panel and the page share **one** card, split by a single hairline (`border-r`). No second card, no gap.
- Panel width 280px (resizable 200–320px). Collapses to `w-0` with a 220ms width transition.
- Below `md` the card is the whole window; navigation moves into a Sheet.
- Content scrollers use `scrollbar-slim overflow-y-auto overscroll-contain`. Optionally mask the scroll edges with a 24px fade.

## App rail (far-left icons)

- Column `w-16 flex flex-col items-center gap-1 py-2` on `bg-app-shell`.
- Item: `flex size-12 flex-col items-center justify-center gap-1 rounded-xl text-muted-foreground transition-colors hover:bg-sidebar-accent/60 hover:text-foreground aria-[current=page]:bg-sidebar-accent aria-[current=page]:text-sidebar-accent-foreground aria-[current=page]:font-medium` — icon `size-5`, label `text-micro truncate`.
- Workspace switcher at top (avatar `size-8 rounded-lg`), account/help at the bottom.

## Panel (secondary nav)

```
Header:   flex h-12 shrink-0 items-center gap-1 pl-5 pr-2.5  → title text-title-sm font-semibold truncate + trailing icon-sm ghost buttons
Body:     scrollbar-slim min-h-0 flex-1 overflow-y-auto px-2 pb-4
Section:  mt-4; heading row: flex h-7 items-center px-3 text-caption font-medium text-muted-foreground + hover-revealed actions (opacity-0 group-hover:opacity-100)
Nav row:  flex min-h-8 w-full items-center gap-2.5 rounded-nav-item px-3 py-1.5 text-left text-body text-muted-foreground transition-colors outline-none
          hover:bg-surface-hover hover:text-foreground
          data-[active=true]:bg-surface-selected data-[active=true]:text-surface-selected-foreground
          focus-visible:outline-2 focus-visible:outline-solid focus-visible:outline-ring
          icon size-4 shrink-0; trailing count ml-auto text-micro tabular-nums text-muted-foreground
```
Collapsible sections rotate a single `ChevronRight` (`size-3 text-faint-foreground`) by 90°.

## Page header

```
<header className="flex h-12 shrink-0 items-center gap-2 border-b px-4 bg-background text-body">
  breadcrumb: crumbs text-muted-foreground hover:text-foreground, separator ChevronRight size-3 text-faint-foreground, last crumb text-foreground font-medium truncate
  spacer flex-1
  actions: ghost icon-sm buttons (each with tooltip + Kbd), then at most one small primary/outline button
</header>
```

Toolbar under it (filters, display options, view switcher): `flex h-10 items-center gap-1.5 px-4 border-b`, controls `size="xs"` or `"sm"`, `outline`/`ghost`; an active filter becomes `brand` or `brandSubtle`.

## List view

- Group header: `sticky top-0 z-sticky flex h-9 items-center gap-2 px-4 bg-muted text-label font-medium` + status icon + count `text-micro text-muted-foreground` + hover "+" button at the end. Rounded `rounded-lg` when inset.
- Row (36px):
  ```
  group/row relative flex h-9 items-center gap-2 px-4 text-body transition-[background-color] duration-150 ease-ui-out
  hover:bg-surface-hover  data-[selected]:bg-surface-selected  data-[cursor]:bg-surface-hover
  ```
  Column order: [checkbox (hover-revealed)] [priority w-[22px]] [id `min-w-[10ch] text-caption tabular-nums text-muted-foreground`] [status w-[22px]] [title `flex-1 truncate`] [chips: labels, project] [due date `text-caption text-muted-foreground`] [assignee avatar size-5].
- Rows have no borders between them; hover/selection tint is the separator.
- Keyboard: J/K move a cursor (`data-cursor`), X selects, Enter opens — no animation on cursor moves.
- Bulk selection shows a floating action bar at bottom-centre: `rounded-xl bg-surface-raised shadow-floating ring-1 ring-floating-border h-10 px-2`.

## Board view

- Columns 280px wide, `gap-3`, horizontally scrolling canvas `p-4`.
- Column: `flex shrink-0 flex-col rounded-xl bg-muted/40 p-2`; header `flex h-8 items-center gap-2 px-1 text-label font-medium` + count.
- Card: `rounded-lg border border-surface-border bg-surface p-3 shadow-surface hover:bg-surface-hover text-body` → line 1 id `text-caption text-muted-foreground` + avatar; line 2 title `line-clamp-2 font-medium`; line 3 chips.
- Dragging: card tilts 1°, scales 101%, `shadow-menu`; drop glides 170ms ease-ui-out. Target column gets `ring-2 ring-brand/30`.

## Detail view (issue/document)

```
┌───────────────────────────── page header (breadcrumb + nav arrows + actions) ──┐
│ main column  max-w-3xl mx-auto px-8 py-6        │ property panel w-[300px]     │
│  title  text-display-sm font-semibold           │ border-l px-4 py-3           │
│  description (rich text, text-body-lg/relaxed)  │ rows: grid grid-cols-[96px_1fr] │
│  sub-items list                                 │   items-center h-8 gap-2     │
│  activity timeline (text-label)                 │   key text-label text-muted… │
│  comment composer (card-like, sticky bottom)    │   value: ghost xs button     │
└─────────────────────────────────────────────────┴──────────────────────────────┘
```

- The property panel can collapse; it opens with a spring (stiffness 420, damping 38).
- Activity entries: `flex gap-2 text-label text-muted-foreground`, actor name `text-foreground font-medium`, relative time `text-caption`. A thin vertical line (`w-px bg-border`) connects avatars.
- Comments are bounded surfaces: `rounded-lg border border-surface-border bg-surface p-3`.

## Settings page

- Left nav (panel rows as above), content `max-w-2xl px-8 py-8`.
- Page title `text-display-sm font-semibold`, description `text-body text-muted-foreground mt-1`.
- Groups are Cards; each setting is a row: `flex items-center justify-between gap-4 py-3 border-b border-border last:border-0` → left `text-body font-medium` + optional `text-caption text-muted-foreground`; right control (switch / select `w-48` / button `sm`).
- Danger zone: a card whose destructive actions use the `destructive` tint button, confirmed in an AlertDialog.

## Command palette (⌘K)

Dialog at `top-[15vh]`, `max-w-xl`, `rounded-xl bg-surface-raised shadow-floating ring-1 ring-floating-border p-0`. Input row `h-12 px-4 text-body-lg border-b` with a search icon; results `max-h-[360px] overflow-y-auto p-1.5`, items like menu items with `h-9` and a right-aligned Kbd; group labels `text-caption text-muted-foreground px-2 pt-2`.

## Responsive

- `< md`: hide rail; panel → Sheet triggered from a header button; page card loses its margins/radius; property panel → Sheet; header actions collapse into a `…` menu.
- Respect `env(safe-area-inset-*)` on the shell.
- Floating launchers occupy the bottom-right; keep bottom bars clear of them.
