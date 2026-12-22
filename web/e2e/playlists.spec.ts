/** The Playlists list and its import picker, in a real layout. */
import { expect, test } from "@playwright/test";

import { PLAYLISTS, playlistMocks } from "./fixtures/playlists";
import { paged } from "./fixtures/route-mock";
import { populatedApp } from "./fixtures/scenarios";
import { expectNothingMoved, openPage } from "./helpers";

const PHONE = { width: 390, height: 844 };
const SMALL_PHONE = { width: 320, height: 568 };

for (const viewport of [PHONE, { width: 1280, height: 800 }]) {
  test(`a search moves nothing while it loads (${viewport.width} px)`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    const list = playlistMocks["GET /playlists"];
    const answer = Promise.withResolvers<void>();
    await openPage(page, {
      path: "/playlists",
      theme: "dark",
      mocks: {
        ...populatedApp,
        "GET /playlists": async (request) => {
          if (request.query.has("q")) await answer.promise;
          return typeof list === "function" ? list(request) : list;
        },
      },
    });
    const search = page.getByRole("searchbox", { name: "Search playlists" });
    const firstPlaylist = page.getByRole("link", { name: "Late Night Drive" });

    await expectNothingMoved(page, search.or(firstPlaylist), async () => {
      await page.keyboard.press("/");
      await page.keyboard.type("night");
      await expect(page.locator("[aria-busy=true]")).toBeVisible();
    });
    await expectNothingMoved(page, search.or(firstPlaylist), async () => {
      answer.resolve();
      await expect(page.getByText("Friday Kitchen")).toBeHidden();
    });
  });
}

for (const viewport of [PHONE, SMALL_PHONE]) {
  test(`the import picker keeps its buttons on screen (${viewport.width} px)`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    await openPage(page, {
      path: "/playlists",
      theme: "dark",
      mocks: populatedApp,
    });
    await page.getByRole("button", { name: /^Import from/ }).click();

    const cancel = page.getByRole("button", { name: "Cancel" });
    if (viewport === SMALL_PHONE) await cancel.scrollIntoViewIfNeeded();
    await expect(cancel).toBeInViewport({ ratio: 1 });
    await cancel.click();
    await expect(page.getByRole("dialog")).toBeHidden();
  });
}

test("a change of sync status moves nothing in the table", async ({ page }) => {
  let status = "synced";
  await openPage(page, {
    path: "/playlists",
    theme: "dark",
    mocks: {
      ...populatedApp,
      "GET /playlists": (request) =>
        paged([
          {
            ...PLAYLISTS[0],
            description: null,
            connector_links: ["spotify", "apple_music"].map(
              (connector_name) => ({
                connector_name,
                sync_direction: "pull",
                sync_status: status,
              }),
            ),
          },
        ])(request),
    },
  });

  await expectNothingMoved(page, page.locator("th, tr"), async () => {
    status = "error";
    await page.reload();
    await expect(page.getByText("Sync failed").first()).toBeVisible();
  });
});

test("the import picker fills a tablet's width", async ({ page }) => {
  await page.setViewportSize({ width: 820, height: 1180 });
  await openPage(page, {
    path: "/playlists",
    theme: "dark",
    mocks: populatedApp,
  });
  await page.getByRole("button", { name: /^Import from/ }).click();

  await expect
    .poll(async () => {
      const box = await page.getByRole("dialog").boundingBox();
      return [box?.x, box?.width];
    })
    .toEqual([0, 820]);
});
