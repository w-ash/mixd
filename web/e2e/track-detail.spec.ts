/** A song's page, where only a real layout can tell what the user sees first. */
import { expect, type Page, test } from "@playwright/test";

import { populatedApp } from "./fixtures/scenarios";
import { LIBRARY, trackStates } from "./fixtures/tracks";
import { expectAccessible, expectNoSideScroll, openPage } from "./helpers";

const TRACK = `/library/${LIBRARY[0].id}`;

const openTrack = (page: Page, state: keyof typeof trackStates | "full") =>
  openPage(page, {
    path: TRACK,
    theme: "dark",
    mocks: {
      ...populatedApp,
      ...(state === "full" ? {} : trackStates[state]),
    },
  });

for (const [device, viewport] of [
  ["phone", { width: 390, height: 844 }],
  ["laptop", { width: 1280, height: 800 }],
] as const) {
  test.describe(`on a ${device}`, () => {
    test.use({ viewport, hasTouch: device === "phone" });

    test("the first screen has the rating, where to listen, and the plays", async ({
      page,
    }) => {
      await openTrack(page, "full");
      const docked = await page.evaluate(() => {
        const probe = document.createElement("div");
        probe.style.height = "var(--docked-height)";
        document.body.append(probe);
        const { offsetHeight } = probe;
        probe.remove();
        return offsetHeight;
      });

      for (const part of [
        page.getByRole("button", { name: /^Star/ }),
        page.getByRole("link", { name: "Spotify", exact: true }),
        page.getByText("143 plays"),
      ]) {
        const box = await part.boundingBox();
        expect(box && box.y + box.height).toBeLessThan(
          viewport.height - docked,
        );
      }
      await expectNoSideScroll(page);
      await expectAccessible(page);
    });

    test("the line about a doubtful match leads to the match", async ({
      page,
    }) => {
      await openTrack(page, "doubtful-match");
      const live = page.getByRole("link", {
        name: "Glass Harbour (Live at Vega)",
      });
      await expect(live).not.toBeInViewport();

      await page.getByRole("button", { name: "Check the match" }).click();

      await expect(live).toBeInViewport({ ratio: 1 });
      await expectNoSideScroll(page);
      await expectAccessible(page);
    });
  });
}

test("rating buttons are 44px wide and high under touch", async ({
  browser,
}) => {
  const page = await browser.newPage({
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    isMobile: true,
  });
  await openTrack(page, "full");
  for (const button of await page
    .getByRole("button", { name: / — |Clear preference/ })
    .all()) {
    const box = await button.boundingBox();
    expect(box?.width).toBeGreaterThanOrEqual(44);
    expect(box?.height).toBeGreaterThanOrEqual(44);
  }
  await page.close();
});

test("the back link returns to the plays that the song was opened from", async ({
  page,
}) => {
  const plays =
    "/library/plays?from=2026-08-01T00%3A00%3A00.000Z&to=2026-09-01T00%3A00%3A00.000Z";
  await openPage(page, { path: plays, theme: "dark", mocks: populatedApp });
  const { href } = new URL(page.url());
  const main = page.getByRole("main");
  await main.getByRole("link", { name: LIBRARY[0].title }).first().click();

  await main.getByRole("link", { name: "Plays", exact: true }).click();

  await expect(page).toHaveURL(href);
});
