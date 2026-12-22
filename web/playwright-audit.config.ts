import { defineConfig } from "@playwright/test";

import base from "./playwright.config";

/**
 * Local page audit: `*.audit.spec.ts` only, which the default config excludes.
 * It writes screenshots to `web/e2e/__audit__/` for review and never runs in CI.
 *
 * Run with: pnpm --prefix web test:e2e:audit
 */
export default defineConfig(base, {
  testMatch: /\.audit\.spec\.ts$/,
  testIgnore: [],
  reporter: "list",
});
