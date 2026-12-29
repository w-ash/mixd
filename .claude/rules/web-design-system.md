---
paths:
  - "web/src/components/**"
  - "web/src/pages/**"
---
# Web Design System

**The feel**: a dim-lit record shop crossed with a design magazine, for DJs, tastemakers, and crate-diggers who care about music. Album art glows on warm, dark surfaces, and data has editorial confidence. Dark is the default; light mode works too.

## Tokens
- Colors, fonts, and animations come from the tokens in `theme.css`.
- Display font: headings, buttons, nav, section titles. Body: descriptions and metadata values. Mono: ISRCs, ids, durations, timestamps.
- CSS animations, 150ms for interaction and 300ms for layout.
- Gold is the one accent. Three levels of depth (inset, flat, elevated): siblings share radius, shadow, and padding, and levels differ. A section container may carry a left accent bar.

## Spacing
Use only these steps.

| Step | px | Use |
|---|---|---|
| 1 | 4 | Label to value, subtitle under title |
| 2 | 8 | List items, badges, icon and text |
| 3 | 12 | Cards in a list, filter controls |
| 4 | 16 | Grid gaps, form fields |
| 6 | 24 | Header to content, filters to table |
| 8 | 32 | Between page sections |
| 12 | 48 | Between settings categories |

Cards take `p-5`, list rows `px-4 py-3`, dialog callouts and editor panels `p-4`, wrapped metadata `gap-x-6 gap-y-2`. A page is `px-page py-8` with `mb-8` after `PageHeader`.

## Controls and states
- WCAG 2.2 AA: touch targets of 44 px, contrast of 4.5:1, `aria-live` for progress.
- Status is icon, color, and words ("Synced 2h ago"), never color alone.
- An action is always visible, muted at rest, and its label says what happens ("Import from Last.fm", not "Run").
- Confirm only what has serious consequences: the title names the action, and the focus starts on Cancel.
- An icon-only button is an `IconButton`, whose label is its accessible name and tooltip. `title=` is only for the full text of something cut off.
- **A control that can't work stays in its place and says why**: `disabledReason` on `IconButton` and `Slider`, `useDisabledReason` in a new control. A missing control or a dead one leaves the user guessing.
- **Whatever sits at the bottom or fills the screen's height leaves `--docked-height` free**, or the player and the mobile nav cover it.
- A table fits its width and never scrolls sideways: give a column's head and cells the same `fit` (`flex`, `hide-first`, `hide-second`).

## Stay away from
Indigo, blue, or purple gradients; glass as a foundation; the same `rounded-xl border bg-card p-4` on everything; pulsing skeletons (ours shimmer); empty states of text only; native form controls.
