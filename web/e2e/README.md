# mixd web E2E tests

Playwright end-to-end suite. See `.claude/rules/web-e2e-patterns.md` for
file-layout, mocking, and assertion conventions.

## Configs

- **`web/playwright.config.ts`** (default) — runs without auth (no
  `VITE_NEON_AUTH_URL`). Excludes `auth-*.spec.ts` via `testIgnore`. Used by
  `pnpm test:e2e` and the `web-e2e` CI job.
- **`web/playwright-auth.config.ts`** — runs with auth enabled, mocked via
  `page.route()`. Used by `pnpm test:e2e:auth`.
- **`web/playwright-audit.config.ts`** — runs `*.audit.spec.ts` only, on top of
  the default config. Used by `pnpm test:e2e:audit`. Never runs in CI.

The default and audit configs start Vite at `E2E_BASE_URL`, or reuse the server
already there. The default is `http://localhost:5173`. Give each worktree its own
port, or its tests run against another worktree's code.

## Mocked data

`fixtures/scenarios.ts` exports `populatedApp`, the whole API for a user with a full
library. A spec spreads its own endpoints over it:

```ts
await openPage(page, {
  path: "/library",
  theme: "dark",
  mocks: {
    ...populatedApp,
    "PUT /tracks/{track_id}/preference": ({ params, body }) => {
      saved.push([params.track_id, body]); // assert on this later
      return json(body);
    },
  },
});
```

- An endpoint is spelled as in `openapi.json`, without `/api/v1`. The Vitest file
  `src/test/e2e-fixtures.test.ts` fails on one that the API doesn't have.
- An answer is `json`, `errorRes`, `pending`, `sse`, `paged`, or a function of the
  request (`fixtures/route-mock.ts`). A call with no mock gets a 404,
  and fails `openPage`; to expect a 404, mock it with `errorRes`.
- `playlistDetail([], makeEntries(5000))` makes a playlist of any size.

`helpers.ts` holds `openPage` and the design checks: `expectAccessible`,
`expectNoSideScroll`, and `expectNothingMoved`.

## Page audit

`pages.audit.spec.ts` captures every entry of `SCENARIOS` at 390, 820, 1280, and
1440 px, light and dark, into the gitignored `e2e/__audit__/<page>/`. It then runs
the accessibility and side-scroll checks, so a failed test still has its image.

```bash
# One state, one width, one theme, on this worktree's own port
E2E_BASE_URL=http://localhost:5181 \
  pnpm --prefix web test:e2e:audit --grep "library/full 1280 dark"
```

To add a state, append to `SCENARIOS`. `mocks` lists only what differs from
`populatedApp`, `act` drives the page first, and `region` captures one element in
place of the page:

```ts
{ name: "library/filters-open", path: "/library", act: openFilters },
```

## Visual regression

`visual.spec.ts` baselines each route × theme as a `toHaveScreenshot`
assertion. Snapshots live in `web/e2e/__screenshots__/visual.spec.ts/`.

### Diff thresholds (set in `playwright.config.ts`)

- `maxDiffPixelRatio: 0.005` — 0.5% of pixels may differ before failure
- `animations: "disabled"` — CSS animations frozen at first frame
- `caret: "hide"` — text cursor masked (fixes flaky-blink false positives)

### Updating baselines (CI-only policy)

**Local-generated PNGs are not accepted.** Font rendering differs across
macOS, Windows, and Linux; mixing platforms produces noisy diffs that
regenerate on every PR. The single source of truth is the Playwright Docker
image used in CI.

**Image ↔ package coupling**: the Docker tag must match `@playwright/test`
in `web/pnpm-lock.yaml` exactly (currently `v1.66.1-noble`) — the browsers
inside the image are revision-locked to the Playwright version, and a skew
kills every test at `browserType.launch`. Baselines are additionally coupled
to the browser build: bumping `@playwright/test` (and therefore the image)
usually drifts antialiasing by ~1% and requires regenerating baselines in
the new image. Bump package, CI image (`.github/workflows/ci.yml`), and
baselines together, reviewing that diffs are drift-only.

To regenerate baselines:

1. Push your branch to a PR.
2. Comment `/update-snapshots` on the PR (or run the workflow manually
   via the Actions tab — `web-e2e` workflow, `update-snapshots: true`).
3. CI runs `playwright test --update-snapshots` inside the pinned image
   and commits the regenerated PNGs to your branch.
4. Pull the auto-commit and continue work.

Until that workflow trigger ships, regenerate locally with the same
Docker image:

```bash
docker run --rm --platform linux/amd64 -e CI=true \
  -v "$PWD":/work -w /work/web \
  mcr.microsoft.com/playwright:v1.66.1-noble \
  bash -c "npm install -g pnpm@12.30.1 \
           && pnpm install --frozen-lockfile \
           && pnpm exec playwright test --update-snapshots"
```

After a change that every page shows, such as a sidebar item, pass
`--update-snapshots=all`: the default rewrites only the images that fail, and a small
change stays under the 0.5% threshold.

Run from the repo root (`$PWD` is mounted at `/work`). `--platform linux/amd64` is
load-bearing on Apple Silicon: CI runs on amd64, and the arm64 image's Chromium renders the
background grain 1–3 levels apart on nearly every pixel. That shifts pixelmatch's
anti-alias detection enough that a diff under the threshold locally fails in CI. Check `git status` afterwards
— only the baselines you intended to change should be modified; anything wider means
the image and `@playwright/test` have skewed.

**Afterwards, reinstall locally**: the container writes Linux binaries into the shared
`web/node_modules`, so the next host `pnpm` run aborts with
`ERR_PNPM_ABORTED_REMOVE_MODULES_DIR_NO_TTY`. Clear it with:

```bash
rm -rf web/node_modules && pnpm --prefix web install
```

Prefer `pnpm exec playwright test --update-snapshots` over
`pnpm test:e2e -- --update-snapshots`. The `--` form was actively broken on
pnpm 11.5 (the flag was silently dropped, the run looked normal, and nothing
regenerated); pnpm 11.20 forwards it correctly, so both work today. `pnpm exec`
stays the documented form because it has no version-dependent behaviour to
remember.

`CI=true` is load-bearing twice over: without a TTY pnpm silently aborts
purging the macOS `node_modules` (and still exits 0 — nothing regenerates),
and it makes Playwright run with the exact CI profile (workers=1, retries=2).

Afterwards run `CI=true pnpm install` on the host again — the container install
replaces `node_modules` platform binaries with Linux ones, and pnpm 11 prompts
before purging them (aborting without a TTY) unless `CI=true` is set.

PNGs that don't match CI font rendering will fail review.

### Adding a route to the visual suite

Append to the `ROUTES` array in `visual.spec.ts`. Each entry generates
`{slug}-{theme}.png` for every theme, from `populatedApp`. If the route reads an
endpoint that has no fixture yet, add one there.

## Running

```bash
pnpm --prefix web test:e2e           # default config (includes visual.spec.ts)
pnpm --prefix web test:e2e:auth      # auth flows only
pnpm --prefix web test:e2e:audit     # page audit → e2e/__audit__/
pnpm --prefix web exec playwright test --update-snapshots  # regenerate (CI only — see above)
pnpm --prefix web exec playwright test --ui  # interactive runner
```
