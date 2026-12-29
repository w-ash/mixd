---
paths:
  - "web/src/**"
---
# Web Frontend Rules

## Where things live
- `ui/` holds primitives, `shared/` what 2 or more pages use, and `pages/` the routes and their data. Before you build a component, look in `ui/`, `shared/`, and the page's own folder: most patterns exist, and the same action or status is the same component everywhere.
- Server state is Tanstack Query; filters, sorting, and paging live in the URL; the rest is local state. A Zustand store (`web/src/stores/`) is only for state that outlives its route and fits neither.
- `web/src/api/generated/` comes from Orval: run `pnpm --prefix web sync-api` and never edit it. No `any`, no `@ts-ignore`.

## Use these, don't rebuild them
- **Data views** go through `shared/QueryStates` with `shared/skeletons.tsx`; a page for one item uses `shared/DetailFallback`. Pass `isLoadingError`, not `isError`, so that a failed background refresh keeps the loaded data, and pass the loading flag as it is (`isLoading` and `isPending` differ on a disabled query).
- **Search pickers** compose `shared/CommandSearchList`; **long lists** use `shared/VirtualRows`.
- **Dialogs** use `ResponsiveDialog`, a bottom sheet on mobile. From `ui/dialog` take only parts such as `DialogHeader`.
- **Mobile or desktop** comes from `useIsMobile()`: one breakpoint, `lg:` (1024px), so an iPad in portrait is mobile.
- **A change the user can take back** offers Undo through `useUndoToast`, not a confirmation. A save that shows at once goes through `useOptimisticWrite`.
- **A link from a list** carries `useBackLinkState`, so that `BackLink` returns to the same filters, sort, and page.
- **A choice of service** uses `useServicesWith(capability)` and `shared/ServiceMenu`, which asks only if there are several.

## Looking at the page
- Use the Playwright tools: `browser_snapshot` for structure, a screenshot of one element for looks. Check 390, 820, and 1280 px, and dark first, because that is what most people see.
- `pnpm --prefix web dev` is enough for layout. For real data start `pnpm dev` with the local `DATABASE_URL` on its line (`CLAUDE.md`), or it runs on production.
- To see every state of a page (loading, empty, error, full), run the page audit in `web/e2e/README.md`.

## Tests
Vitest files sit beside the component. Render with `renderWithProviders()` from `#/test/test-utils`, and override the generated MSW handlers with `server.use(...)`.
