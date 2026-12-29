/** A song's page, where only a real layout can tell what the user sees first. */
import { expect, type Locator, type Page, test } from "@playwright/test";

import { json } from "./fixtures/route-mock";
import { populatedApp } from "./fixtures/scenarios";
import {
  LIBRARY,
  makeTrackDetail,
  trackPage,
  trackStates,
} from "./fixtures/tracks";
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

test("a long word in the header wraps, and never moves the page", async ({
  page,
}) => {
  const artist = "www.thequickbrownfoxrecords.bandcamp";
  await page.setViewportSize({ width: 320, height: 640 });
  await openPage(page, {
    path: TRACK,
    theme: "dark",
    mocks: {
      ...populatedApp,
      ...trackPage({ artists: [{ name: artist }], album: artist }),
    },
  });
  await expect(page.getByRole("main").getByText(artist).first()).toBeVisible();
  await expectNoSideScroll(page);
});

test("on a phone, Tab goes from the rating to the action below it", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openTrack(page, "full");
  const main = page.getByRole("main");
  const rating = main.getByRole("button", { name: /^Star/ });
  const action = main.getByRole("button", { name: "Add to playlist" });
  const top = async (control: typeof rating) =>
    (await control.boundingBox())?.y ?? Number.NaN;
  expect(await top(rating)).toBeLessThan(await top(action));

  const isRatingFirst = await rating.evaluate(
    (first, second) =>
      Boolean(
        first.compareDocumentPosition(second as Node) &
          Node.DOCUMENT_POSITION_FOLLOWING,
      ),
    await action.elementHandle(),
  );
  expect(isRatingFirst).toBe(true);
});

for (const width of [390, 1280]) {
  test(`the header stands still while the song loads, at ${width}px`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 844 });
    let answer = () => {};
    const isAsked = new Promise<void>((resolve) => {
      answer = resolve;
    });
    await openPage(page, {
      path: TRACK,
      theme: "dark",
      mocks: {
        ...populatedApp,
        "GET /tracks/{track_id}": async () => {
          await isAsked;
          return json(makeTrackDetail());
        },
      },
    });
    const header = page.locator("main .border-b").first();
    const bars = header.locator('[data-slot="skeleton"]');
    const top = async (part: Locator) =>
      (await part.boundingBox())?.y ?? Number.NaN;
    const loading = [await top(bars.nth(1)), await top(bars.nth(4))];

    answer();
    const title = page.getByRole("heading", { level: 1 });
    await title.waitFor();

    const rating = header.getByRole("button", { name: /^Star/ });
    for (const [i, part] of [title, rating].entries()) {
      expect(Math.abs((await top(part)) - loading[i])).toBeLessThan(12);
    }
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
    .getByRole("button", { name: / — |Clear rating/ })
    .all()) {
    const box = await button.boundingBox();
    expect(box?.width).toBeGreaterThanOrEqual(44);
    expect(box?.height).toBeGreaterThanOrEqual(44);
  }
  await page.getByText("Matching details").click();
  const merge = await page
    .getByRole("button", { name: "Merge with…" })
    .boundingBox();
  expect(merge?.height).toBeGreaterThanOrEqual(44);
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
