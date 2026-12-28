/** The player bar beside everything else that keeps to the bottom of the screen. */
import { expect, type Locator, type Page, test } from "@playwright/test";

import { NOTHING_PLAYS, playingMocks } from "./fixtures/now-playing";
import { json } from "./fixtures/route-mock";
import { populatedApp } from "./fixtures/scenarios";
import { LIBRARY, writableLibrary } from "./fixtures/tracks";
import { WF_A } from "./fixtures/workflows";
import { openPage, THEMES } from "./helpers";

const PHONE = { width: 390, height: 844 };
const LAPTOP = { width: 1280, height: 800 };

const player = (page: Page) =>
  page.getByRole("region", { name: "Now playing" });

const boxOf = async (locator: Locator) => {
  const box = await locator.boundingBox();
  if (!box) throw new Error("The element is not on the page");
  return { ...box, bottom: box.y + box.height };
};

/** Fail unless `upper` ends where `lower` starts, or before. */
async function expectAbove(upper: Locator, lower: Locator) {
  const [{ bottom }, { y }] = [await boxOf(upper), await boxOf(lower)];
  expect(bottom).toBeLessThanOrEqual(y + 1);
}

/** Fail when the page itself scrolls, on a page that fills the screen. */
const expectFillsScreen = async (page: Page) =>
  expect(
    await page.evaluate(
      () => document.documentElement.scrollHeight - innerHeight,
    ),
  ).toBeLessThanOrEqual(0);

for (const [device, viewport] of [
  ["phone", PHONE],
  ["laptop", LAPTOP],
] as const) {
  test.describe(device, () => {
    test.use({ viewport });

    test("the end of the page, and the bar of a selection, stay clear", async ({
      page,
    }) => {
      await openPage(page, {
        path: "/library",
        theme: "dark",
        mocks: { ...populatedApp, ...playingMocks() },
      });
      if (device === "phone") {
        await expectAbove(
          player(page),
          page.getByRole("navigation", { name: "Mobile navigation" }),
        );
      }
      await page
        .getByRole("checkbox", { name: `Select ${LIBRARY[0].title}` })
        .filter({ visible: true })
        .click();
      const selection = page.getByRole("region", { name: "Bulk selection" });
      await expectAbove(selection, player(page));

      await selection.getByRole("button", { name: "Clear selection" }).click();
      await page.evaluate(() => scrollTo(0, document.body.scrollHeight));
      await expectAbove(
        page.getByText(LIBRARY[LIBRARY.length - 1].title).last(),
        player(page),
      );
    });

    test("folds, stays folded, and gives the room back", async ({ page }) => {
      await openPage(page, {
        path: "/library",
        theme: "dark",
        mocks: { ...populatedApp, ...playingMocks() },
      });
      const open = await boxOf(player(page));
      await page.getByRole("button", { name: "Fold the player" }).click();
      const folded = await boxOf(player(page));
      expect(folded.height).toBeLessThan(open.height);
      expect(folded.bottom).toBeCloseTo(open.bottom, 0);

      await page.reload();
      await expect(
        page.getByRole("button", { name: "Unfold the player" }),
      ).toBeVisible();
    });
  });
}

test("a toast on a laptop opens above the player", async ({ page }) => {
  await page.setViewportSize(LAPTOP);
  await openPage(page, {
    path: "/library",
    theme: "dark",
    mocks: { ...populatedApp, ...writableLibrary(), ...playingMocks() },
  });
  await page
    .getByRole("button", { name: `Preference for ${LIBRARY[0].title}` })
    .click();
  await page.getByRole("menuitemradio", { name: /^Nah/ }).click();
  const toast = page.getByRole("listitem").filter({ hasText: "set to Nah" });
  await expect(toast).toBeVisible();
  await expect
    .poll(async () => (await boxOf(toast)).bottom)
    .toBeLessThanOrEqual((await boxOf(player(page))).y);
});

test.describe("touch", () => {
  test.use({ viewport: PHONE, hasTouch: true, isMobile: true });

  test("a tap on a button that can't work gives its reason", async ({
    page,
  }) => {
    await openPage(page, {
      path: "/library",
      theme: "dark",
      mocks: { ...populatedApp, ...playingMocks() },
    });
    // Playwright itself waits for a button that is not disabled.
    await page.getByRole("button", { name: "Previous" }).tap({ force: true });
    await expect(page.getByRole("tooltip")).toHaveText(
      /Spotify doesn't allow this right now\./,
    );
  });
});

test("a drag on the slider sends one position", async ({ page }) => {
  const seeks: unknown[] = [];
  await page.setViewportSize(LAPTOP);
  await openPage(page, {
    path: "/library",
    theme: "dark",
    mocks: {
      ...populatedApp,
      ...playingMocks(),
      "POST /now-playing/{action}": ({ params, body }) => {
        seeks.push([params.action, body]);
        return json({
          outcome: "done",
          message: null,
          retry_after_seconds: null,
        });
      },
    },
  });
  const track = await boxOf(
    page.getByRole("slider", { name: "Position in the song" }).locator("../.."),
  );
  const y = track.y + track.height / 2;
  await page.mouse.move(track.x + track.width / 4, y);
  await page.mouse.down();
  await page.mouse.move(track.x + track.width / 3, y, { steps: 4 });
  await page.mouse.move(track.x + track.width / 2, y, { steps: 4 });
  await page.mouse.up();

  await expect.poll(() => seeks).toEqual([["seek", { position_ms: 125_000 }]]);
});

/** The player and what it stands beside, in CSS pixels. */
const LOWER_PART = 400;

const SCENES = [
  { slug: "phone", viewport: PHONE, path: "/library" },
  { slug: "laptop", viewport: LAPTOP, path: "/library" },
  {
    slug: "editor",
    viewport: LAPTOP,
    path: `/workflows/${WF_A}/edit`,
  },
  { slug: "chat", viewport: PHONE, path: "/chat" },
] as const;

test.describe("Visual Regression", () => {
  for (const { slug, viewport, path } of SCENES) {
    for (const theme of THEMES) {
      test(`${slug} (${theme})`, async ({ page }) => {
        await page.setViewportSize(viewport);
        await openPage(page, {
          path,
          theme,
          mocks: { ...populatedApp, ...playingMocks() },
        });
        await expect(player(page)).toBeVisible();
        if (slug === "editor" || slug === "chat") await expectFillsScreen(page);
        await expect(page).toHaveScreenshot(`${slug}-${theme}.png`, {
          clip: {
            x: 0,
            y: viewport.height - LOWER_PART,
            width: viewport.width,
            height: LOWER_PART,
          },
        });
      });
    }
  }
});

test("takes no room when nothing plays", async ({ page }) => {
  await page.setViewportSize(LAPTOP);
  await openPage(page, {
    path: `/workflows/${WF_A}/edit`,
    theme: "dark",
    mocks: { ...populatedApp, "GET /now-playing": json(NOTHING_PLAYS) },
  });
  await expect(player(page)).toHaveCount(0);
  await expectFillsScreen(page);
});
