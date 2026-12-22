---
paths:
  - "web/e2e/**"
  - "web/playwright.config.ts"
  - "web/playwright-auth.config.ts"
---
# Web E2E Test Rules (Playwright)

E2E covers full user flows that span routing, auth, and rendering. Component-level behavior belongs in Vitest (`web/src/**/*.test.tsx`).

## Configs

- **`playwright.config.ts`** (default) — runs without auth. Used by `pnpm test:e2e` and the `web-e2e` CI job. Excludes `auth-*`, `navigation`, `playlist-browse`, and `*.audit` specs via `testIgnore`.
- **`playwright-auth.config.ts`** — runs with auth enabled, mocked via `page.route()`. Used by `pnpm test:e2e:auth`.
- **`playwright-audit.config.ts`** — runs only `*.audit.spec.ts` (local visual-audit harnesses, see below). Used by `pnpm test:e2e:audit`. Never runs in CI.

## Layout

- One `.spec.ts` file per user flow (`auth-smoke.spec.ts`, `navigation.spec.ts`, `playlist-browse.spec.ts`, `visual.spec.ts`).
- Imports: `import { expect, test } from "@playwright/test";`
- Group related tests with `test.describe("Flow Name", () => { ... })`.
- For multi-action flows (filter → apply → verify), wrap each phase in `await test.step("phase name", async () => { ... })` so failures point at the failing phase.

## Network mocking

E2E runs against a Vite dev server with no real backend. Use `page.route()` for single-page interception (`browserContext.route()` only when popups need the same handler).
- `installApi` in `fixtures/route-mock.ts` is the one mocker; `openPage` in `helpers.ts` installs it, fixes the clock, sets the theme, and settles the page. Start from `populatedApp` (`fixtures/scenarios.ts`) and override single endpoints.
- A call with no mock gets a 404 and fails `openPage`. To expect a 404, mock it with `errorRes`. Never mock an error as a 5xx: `query-client` retries those, so the page shows its loading state.
- Only `/api/v1/` is the backend. Vite serves the app's own source under `/src/api/`, so a bare `/api/` match hijacks the module graph.

## Visual regression

`visual.spec.ts` baselines each route × theme via `toHaveScreenshot`. Snapshots live under `web/e2e/__screenshots__/visual.spec.ts/`.

- **Baselines are Linux amd64-only**: generated in the Playwright Docker image pinned in `.github/workflows/ci.yml` (currently `mcr.microsoft.com/playwright:v1.65.2-noble`; the tag MUST match `@playwright/test` in `web/pnpm-lock.yaml` or browsers fail to launch) run with `--platform linux/amd64`. Local macOS PNGs won't match, and neither do arm64 Docker renders: the grain overlay rasterizes 1–3 levels apart between arm64 and amd64, enough to move a diff across `maxDiffPixelRatio`. Regenerate via the Docker procedure in `web/e2e/README.md`; a browser bump drifts antialiasing ~1%, so baselines regenerate with every Playwright bump.
- **Every route renders populated data** through `openPage`. The page reads its theme from `/settings` and defaults to dark, so `emulateMedia` alone never produces a light render.
- Diff config (in `playwright.config.ts`): `maxDiffPixelRatio: 0.005`, `animations: "disabled"`, `caret: "hide"`.
- Mask dynamic content (relative timestamps, avatars) at the locator level when adding new pages.
- The blanket `*.png` rule in `.gitignore` is overridden by `!web/e2e/__screenshots__/**/*.png` so baselines commit.

## Page audit (every state of every page)

`pages.audit.spec.ts` captures each entry of `SCENARIOS` at 390, 820, 1280, and 1440 px, light and dark, into the gitignored `web/e2e/__audit__/`, then fails on a serious axe finding, a sideways scroll, or an API call with no mock. It is a **local** tool, apart from `visual.spec.ts` (the CI baselines). Usage and the port variable are in `web/e2e/README.md`.

- To cover a new state, add a few lines to `SCENARIOS`, with an interaction step if it needs one.
- Fixtures are typed against the generated model, and `src/test/e2e-fixtures.test.ts` fails on an endpoint that the API doesn't have.
- `expectNothingMoved` proves that opening an editor or menu shifts nothing.
- Open the images and judge them against `web-design-system.md`; passing checks don't make a page look right.

## Assertions

- Use semantic locators: `page.getByRole("link", { name: /playlists/i })`, `page.getByRole("heading", { level: 1 })`.
- Wait via `expect(page).toHaveURL(/regex/)` and `await expect(locator).toBeVisible()`.
- Auth redirects need a generous timeout (`{ timeout: 15000 }`) — Neon Auth SDK does multiple round trips.

## Anti-patterns

- `page.waitForTimeout(n)` — flaky and masks real issues. Use `expect(locator).toBeVisible()` or `locator.waitFor()`.
- `page.waitForSelector(...)` — superseded by `locator.waitFor({ state: "visible" })`.
- Hardcoded URL strings in `toHaveURL` — prefer regex (`/\/auth\/sign-in/`) so trailing slashes and query params don't break the assertion.
- `trace: "on"` — too much storage. Mixd uses `trace: "on-first-retry"`; keep it that way.
- Locally-generated visual baselines — Linux/macOS font rendering differs and produces noise on every PR. CI Docker is the only acceptable source.
- Full-page screenshots when a component-level region would suffice — slower diffs and harder to read.

## When E2E vs Vitest

- **E2E** — routing, auth flows, multi-page navigation, layout integration, anything that needs a real browser.
- **Vitest** — component behavior, hooks, query mocking via MSW, isolated UI state. Default to Vitest unless the test genuinely needs a browser.

## Running

- `pnpm --prefix web test:e2e` — full Playwright suite (default config).
- `pnpm --prefix web test:e2e:auth` — auth-smoke only (when iterating).
- `pnpm --prefix web test:e2e:audit` — visual-audit harnesses → screenshots in `web/e2e/__audit__/` (local only, never CI).
- `web-e2e` GitHub Actions job runs the full suite in the pinned Playwright Docker image on every PR; visual diffs land in `playwright-report/` artifacts.
