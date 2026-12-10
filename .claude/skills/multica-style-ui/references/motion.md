# Motion

Motion explains a change where it happens — where the selection went, what opened, what was removed, why content moved. Every layout change triggered by the user or by live data gets motion by default.

## Tokens

```ts
export const UI_EASE_OUT = [0.23, 1, 0.32, 1] as const;   // CSS: ease-ui-out — entering, moving, resizing
export const UI_EASE_IN  = [0.4, 0, 1, 1] as const;       // CSS: ease-ui-in  — leaving
export const UI_MOTION_DURATION = { micro: 0.1, fast: 0.15, standard: 0.2 } as const;

export const UI_INDICATOR_SPRING = { type: "spring", stiffness: 500, damping: 38 } as const;            // tab / segmented indicators
export const UI_SPRING_SNAPPY    = { type: "spring", stiffness: 520, damping: 36, mass: 0.8 } as const; // chips, badges, pops
export const UI_SPRING_PANEL     = { type: "spring", stiffness: 420, damping: 38, mass: 0.8 } as const; // drawers, side panels
export const UI_SPRING_GENTLE    = { type: "spring", stiffness: 340, damping: 32 } as const;            // layout reflows
```

| Duration | Use |
|---|---|
| 100ms | exits, icon swaps, hover/press feedback |
| 150ms | entries, row add/remove, small size changes |
| 200ms | indicators, expand/collapse, container resize |

Rules: never above 200ms for UI; exit shorter than entry; never block input (a click mid-animation acts on the end state).

## Per interaction

- **Overlays** (dialog, menu, popover, select, tooltip): fade + scale from 95% toward the trigger, 100–150ms ease-ui-out; exit reversed and shorter. Keep content mounted (and its data unchanged) until the exit finishes. Sheets slide from their edge.
- **Expand/collapse**: animate height + opacity together, 150–200ms ease-ui-out; content below moves, never jumps. Rotate one chevron 90° — don't swap icons. Clip (`overflow:hidden`) only while animating so focus rings aren't cut off at rest. For small hints: `grid-rows-[0fr] → grid-rows-[1fr]` transition.
- **List rows**: removed rows collapse height/margin/opacity 150ms (`AnimatePresence initial={false}`); new/live rows fade in with ≤4px upward motion, 150ms. First render and virtualised mounts never animate.
- **Content switch** (tabs, views, filters): old fades out 100ms ease-ui-in, new fades in 150ms ease-ui-out. Container keeps its height while loading, then eases to the new height (200ms). Slide (≤12px, 160ms) only when order matters (next/previous).
- **Selected indicator**: one indicator element moves between options; labels stay put. Use `layoutId` or measured left/width with `UI_INDICATOR_SPRING`.
- **Values**: changing numbers animate digit-by-digit (`@number-flow/react`); progress bars transition `width` 150–200ms; copy → check icon crossfades with slight scale ~140ms; colour changes use `transition-colors`.
- **Buttons**: `active:scale-[0.98]`, colour transitions 100ms.
- **Drag & drop**: lifted item tilts 1°, scales 101%, gets `shadow-menu`, follows pointer without easing; on drop glides into place 170ms ease-ui-out. Cancelled drops don't glide.
- **Loading**: skeletons via `.animate-skeleton` (hidden for 200ms so fast data never flashes).

## Do not animate

Rapid keyboard navigation (J/K), tab-body switches in a desktop tab bar, rows mounted by virtual scrolling, anything that follows the pointer (panel resize, canvas pan/zoom).

## Reduced motion

`prefers-reduced-motion` means instant: no movement, no size animation, no replacement fade. Every CSS animation/transition carries `motion-reduce:transition-none` / `motion-reduce:animate-none`; JS motion checks `useReducedMotion()` and uses `duration: 0`.

## Performance

Prefer `transform`/`opacity`. Animate width/height only on the container that actually changes. Never read layout (`getBoundingClientRect`) per frame — measure once, then animate between values. Pause looping animations off-screen. In Tailwind v4, `scale-*`/`translate-*` write standalone `scale`/`translate` properties, so hand-written transitions must name them: `transition-[translate,opacity]`, not `transition-[transform,opacity]`.

Leaving content takes no input: set `inert` on exiting elements.
