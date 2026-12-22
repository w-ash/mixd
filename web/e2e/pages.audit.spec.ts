/**
 * Page audit: every scenario at four widths, light and dark.
 *
 * A local inspection tool, not a CI gate. It writes
 * `e2e/__audit__/<page>/<state>-<width>-<theme>.png` for review, then runs the
 * accessibility and side-scroll checks, so a red test still has its image.
 *
 *   pnpm --prefix web test:e2e:audit --grep "library/full"
 */
import { test } from "@playwright/test";

import { mocksOf, populatedApp, SCENARIOS } from "./fixtures/scenarios";
import {
  expectAccessible,
  expectNoSideScroll,
  openPage,
  THEMES,
} from "./helpers";

const VIEWPORTS = [
  { width: 390, height: 844 },
  { width: 820, height: 1180 },
  { width: 1280, height: 800 },
  { width: 1440, height: 900 },
];

for (const scenario of SCENARIOS) {
  const { name, path, act, region, widths } = scenario;
  for (const viewport of VIEWPORTS) {
    if (widths && !widths.includes(viewport.width)) continue;
    for (const theme of THEMES) {
      test(`${name} ${viewport.width} ${theme}`, async ({ page }) => {
        await page.setViewportSize(viewport);
        const settle = await openPage(page, {
          path,
          theme,
          mocks: {
            ...populatedApp,
            ...mocksOf(scenario),
          },
        });
        await act?.(page);
        if (act) await settle();

        const shot = {
          path: `e2e/__audit__/${name}-${viewport.width}-${theme}.png`,
          animations: "disabled",
          caret: "hide",
        } as const;
        await (region?.(page).screenshot(shot) ??
          page.screenshot({ ...shot, fullPage: true }));

        const checks = await Promise.allSettled([
          expectNoSideScroll(page),
          expectAccessible(page),
        ]);
        const failures = checks.flatMap((check) =>
          check.status === "rejected" ? [check.reason.message] : [],
        );
        if (failures.length > 0) throw new Error(failures.join("\n\n"));
      });
    }
  }
}
