/** The player bar beside everything else that keeps to the bottom of the screen. */
import { expect, type Locator, type Page, test } from "@playwright/test";

import type { NowPlayingSchema } from "../src/api/generated/model/nowPlayingSchema";
import {
  NOTHING_PLAYS,
  NOW_PLAYING,
  playingMocks,
} from "./fixtures/now-playing";
import { json } from "./fixtures/route-mock";
import { populatedApp } from "./fixtures/scenarios";
import { LIBRARY, writableLibrary } from "./fixtures/tracks";
import { WF_A } from "./fixtures/workflows";
import { openPage, THEMES } from "./helpers";

const PHONE = { width: 390, height: 844 };
const LAPTOP = { width: 1280, height: 800 };

/** The answer to an action that worked. */
const DONE = { outcome: "done", message: null, retry_after_seconds: null };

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
        return json(DONE);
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

for (const end of ["is let go where it began", "is cut off"] as const) {
  test(`the slider follows the song again after a drag that ${end}`, async ({
    page,
  }) => {
    const sent: string[] = [];
    let playing: NowPlayingSchema = {
      ...NOW_PLAYING.song,
      state: "paused",
      progress_ms: 100_000,
    };
    await page.setViewportSize(LAPTOP);
    await openPage(page, {
      path: "/library",
      theme: "dark",
      mocks: {
        ...populatedApp,
        ...playingMocks(),
        "GET /now-playing": () => json(playing),
        "POST /now-playing/{action}": ({ params }) => {
          sent.push(params.action);
          return json(DONE);
        },
      },
    });
    const slider = page.getByRole("slider", { name: "Position in the song" });
    const thumb = await boxOf(slider);
    const x = thumb.x + thumb.width / 2;
    const y = thumb.y + thumb.height / 2;
    const moved = expect(slider).not;
    if (end === "is cut off") {
      // A touch that the system takes away, as for a call.
      const touch = await page.context().newCDPSession(page);
      const send = (
        type: "touchStart" | "touchMove" | "touchCancel",
        touchPoints: { x: number; y: number }[],
      ) => touch.send("Input.dispatchTouchEvent", { type, touchPoints });
      await send("touchStart", [{ x, y }]);
      await send("touchMove", [{ x: x + 80, y }]);
      await moved.toHaveAttribute("aria-valuetext", /^1:40/);
      await send("touchCancel", []);
    } else {
      await page.mouse.move(x, y);
      await page.mouse.down();
      await page.mouse.move(x + 80, y, { steps: 5 });
      await moved.toHaveAttribute("aria-valuetext", /^1:40/);
      await page.mouse.move(x, y, { steps: 5 });
      await page.mouse.up();
    }
    await expect(slider).toHaveAttribute("aria-valuetext", /^1:40/);

    playing = { ...playing, progress_ms: 170_000 };
    await page.getByRole("button", { name: "Next" }).click();
    await expect(slider).toHaveAttribute("aria-valuetext", /^2:50/);
    expect(sent).toEqual(["next"]);
  });
}

test("a press while offline fails at once and is never sent", async ({
  page,
  context,
}) => {
  const sent: string[] = [];
  await openPage(page, {
    path: "/library",
    theme: "dark",
    mocks: {
      ...populatedApp,
      ...playingMocks(),
      "POST /now-playing/{action}": ({ params }) => {
        sent.push(params.action);
        return json(DONE);
      },
    },
  });
  // A mocked route answers offline too, so it has to fail as the network does.
  const actions = "**/api/v1/now-playing/*";
  await page.route(actions, (route) => route.abort("internetdisconnected"));
  await context.setOffline(true);
  const next = page.getByRole("button", { name: "Next" });
  await next.click();
  await expect(page.getByText("Couldn't skip to the next song")).toBeVisible();

  await page.unroute(actions);
  await context.setOffline(false);
  // The press that follows is the first that arrives.
  await page.getByRole("button", { name: "Pause" }).click();
  await expect.poll(() => sent).toEqual(["pause"]);
});

for (const [width, height] of [
  [667, 375],
  [844, 390],
  [390, 480],
  [375, 553],
]) {
  test(`the chat can be typed in at ${width} x ${height}`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await openPage(page, {
      path: "/chat",
      theme: "dark",
      mocks: { ...populatedApp, ...playingMocks() },
    });
    const field = page.getByRole("textbox", {
      name: "Message to the assistant",
    });
    await expectAbove(field, player(page));
    await expectFillsScreen(page);
    const last = page.getByRole("button", { name: /^Make an upbeat/ });
    await last.scrollIntoViewIfNeeded();
    await expectAbove(last, field);

    await page.getByRole("button", { name: "Fold the player" }).click();
    await expectAbove(field, player(page));
    await expectFillsScreen(page);
  });
}

for (const width of [600, 768, 820]) {
  test(`the title has room at ${width} px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 1000 });
    await openPage(page, {
      path: "/library",
      theme: "dark",
      mocks: { ...populatedApp, ...playingMocks() },
    });
    const title = player(page).getByTitle(/^The Long Way Down/);
    expect((await boxOf(title)).width).toBeGreaterThan(300);
  });
}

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
