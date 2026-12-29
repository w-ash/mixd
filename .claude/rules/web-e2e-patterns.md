---
paths:
  - "web/e2e/**"
  - "web/playwright.config.ts"
  - "web/playwright-auth.config.ts"
---
# Web E2E Test Rules

E2E is for what needs a real browser: routing, sign-in, flows across pages, layout. Everything else is a Vitest test. `web/e2e/README.md` has the configs, the mocks, the page audit, and the baseline procedure; read it before you add a page, a state, or a baseline.

- Open a page with `openPage` and mock with `installApi`: start from `populatedApp` and override single endpoints. A call without a mock fails the test.
- Mock an error as a 4xx with `errorRes`. `query-client` retries a 5xx, so the page would show its loading state.
- Match only `/api/v1/`. Vite serves the app's own source under `/src/api/`, and a bare `/api/` catches that too.
- **Make baselines only in the CI's Docker image, with `--platform linux/amd64`.** macOS and arm64 renders differ enough to fail in CI. The image tag must equal the `@playwright/test` version, and a new version needs new baselines.
- Mask what changes with time, such as relative timestamps.
- Find elements by role and wait with `expect(...)`, never `waitForTimeout`. A redirect to sign-in needs `{ timeout: 15000 }`, because it makes several round trips.
- A page that passes its checks can still look wrong: open the audit's images and judge them against `web-design-system.md`.
