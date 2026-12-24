import { expect, test } from "@playwright/test";

import { populatedApp } from "./fixtures/scenarios";
import { albumIdOf } from "./fixtures/tracks";
import { openPage, THEMES } from "./helpers";

/**
 * Visual-regression baselines for the primary routes, fully populated.
 *
 * Baselines under `web/e2e/__screenshots__/visual.spec.ts/` are
 * Linux/amd64-only — generated in the Playwright Docker image used by CI.
 * Local macOS PNGs, and arm64 renders from Docker on Apple Silicon, won't
 * match; regenerate via the Docker procedure documented in
 * `web/e2e/README.md`.
 */
const ROUTES = [
  { path: "/", slug: "dashboard" },
  { path: "/library", slug: "library" },
  { path: "/artists", slug: "artists" },
  { path: "/albums", slug: "albums" },
  { path: `/albums/${albumIdOf("Tidal Rooms")}`, slug: "album-detail" },
  { path: "/playlists", slug: "playlists" },
  { path: "/workflows", slug: "workflows" },
  { path: "/settings/integrations", slug: "settings-integrations" },
  { path: "/settings/sync", slug: "settings-sync" },
  { path: "/settings/tags", slug: "settings-tags" },
  { path: "/settings/activity", slug: "settings-activity" },
] as const;

test.describe("Visual Regression", () => {
  for (const theme of THEMES) {
    for (const { path, slug } of ROUTES) {
      test(`${slug} (${theme})`, async ({ page }) => {
        await openPage(page, { path, theme, mocks: populatedApp });
        await expect(page).toHaveScreenshot(`${slug}-${theme}.png`, {
          fullPage: true,
        });
      });
    }
  }
});
