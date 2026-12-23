import { expect, type Page, test } from "@playwright/test";

import { fixtureId } from "./fixtures/atoms";
import {
  makeEntries,
  pageStates,
  playlistDetail,
} from "./fixtures/playlist-detail";
import { PLAYLISTS } from "./fixtures/playlists";
import { json } from "./fixtures/route-mock";
import { holdTrack, populatedApp, trackButton } from "./fixtures/scenarios";
import { expectNothingMoved, openPage } from "./helpers";

const PLAYLIST = `/playlists/${fixtureId("playlist", 1)}`;
const NAME = PLAYLISTS[0].name;

/** Open a playlist whose API keeps each new order. */
async function openPlaylist(page: Page, count: number) {
  let entries = makeEntries(count);
  const titles = entries.map(({ track }) => track.title);
  await openPage(page, {
    path: PLAYLIST,
    theme: "dark",
    mocks: {
      ...populatedApp,
      ...playlistDetail([], entries),
      "GET /playlists/{playlist_id}/tracks": () =>
        json({ data: entries, total: count, limit: 10_000, offset: 0 }),
      "PATCH /playlists/{playlist_id}/tracks/reorder": ({ body }) => {
        const { entry_ids } = body as { entry_ids: string[] };
        entries = entry_ids.flatMap(
          (id) => entries.find((entry) => entry.id === id) ?? [],
        );
        return json({});
      },
    },
  });
  return titles;
}

/** The first titles on screen, from top to bottom. */
const expectFirst = (page: Page, titles: string[]) =>
  expect
    .poll(async () =>
      (
        await page.locator("tbody a[href^='/library/']").allTextContents()
      ).slice(0, titles.length),
    )
    .toEqual(titles);

async function drag(page: Page, title: string, onto: string) {
  await holdTrack(page, title, onto);
  await page.mouse.up();
}

test.describe("Playlist editing", () => {
  test("a drop moves one track, and then the whole selection", async ({
    page,
  }) => {
    const [a, b, c, d] = await openPlaylist(page, 6);

    await drag(page, a, c);
    await expectFirst(page, [b, c, a, d]);

    await page.getByRole("checkbox", { name: `Select ${d}` }).click();
    await page.getByRole("checkbox", { name: `Select ${c}` }).click();
    await drag(page, d, b);
    await expectFirst(page, [c, d, b, a]);

    await page.keyboard.press("Control+z");
    await expectFirst(page, [b, c, a, d]);
  });

  test("a moved row keeps the focus and stays in view", async ({ page }) => {
    const titles = await openPlaylist(page, 60);
    const grip = trackButton(page, "Reorder", titles[0]);

    await grip.focus();
    for (let i = 0; i < 20; i++) await page.keyboard.press("Alt+ArrowDown");
    await expect(grip).toBeFocused();
    await expect(grip).toBeInViewport();

    const menu = trackButton(page, "More actions for", titles[0]);
    // By keyboard, because the Undo toast can lie over the open menu.
    await menu.press("Enter");
    await page.getByRole("menuitem", { name: "Move to bottom" }).press("Enter");
    await expect(menu).toBeFocused();
    await expect(menu).toBeInViewport();
  });

  test("a row carried by keyboard moves one place at a time while the page scrolls", async ({
    page,
  }) => {
    const [first] = await openPlaylist(page, 120);
    const grip = trackButton(page, "Reorder", first);
    const row = page.locator("tr", { has: grip });
    const place = () =>
      row.evaluate((el) => Math.round(el.getBoundingClientRect().y + scrollY));
    const [start, next] = await page
      .locator("tbody tr")
      .evaluateAll((rows) =>
        rows.slice(0, 2).map((el) => (el as HTMLElement).offsetTop),
      );

    await grip.focus();
    const from = await place();
    await page.keyboard.press("Space");
    // A tooltip or a menu that leaves the page during the scroll.
    await page.evaluate(() =>
      addEventListener("scroll", () => document.body.append("\n"), {
        once: true,
      }),
    );
    for (const step of [1, 2, 3]) {
      await page.keyboard.press("ArrowDown");
      await expect.poll(place).toBe(from + step * (next - start));
      await expect(row.locator("td").nth(2)).toHaveText(String(step + 1));
    }
  });

  test("nothing shifts on hover, on focus, or when an editor opens", async ({
    page,
  }) => {
    const [first] = await openPlaylist(page, 6);
    const content = page.locator(
      "h1, h1 + p, button:has-text('Add tracks'), tr",
    );
    const name = page.getByRole("button", { name: NAME, exact: true });

    await expectNothingMoved(page, content, () => name.hover());
    await expectNothingMoved(page, content, () => name.focus());
    await expectNothingMoved(page, content, () => name.click());
    await page.keyboard.press("Escape");
    await expectNothingMoved(page, content, () =>
      trackButton(page, "Reorder", first).focus(),
    );
    await expectNothingMoved(page, content, () =>
      trackButton(page, "More actions for", first).click(),
    );
  });

  for (const width of [390, 1280]) {
    test(`long text keeps its lines when its editor opens, at ${width} px`, async ({
      page,
    }) => {
      await page.setViewportSize({ width, height: 900 });
      await openPage(page, {
        path: PLAYLIST,
        theme: "dark",
        mocks: { ...populatedApp, ...pageStates["long-name"] },
      });
      const header = page.locator("h1, h1 + p");

      for (const text of [/^Songs to Play/, /^An overlong/]) {
        const button = page.getByRole("button", { name: text });
        const box = await button.boundingBox();
        await expectNothingMoved(page, header, () => button.click());
        const field = page.getByRole("textbox");
        expect(await field.boundingBox()).toEqual(box);
        // Text that wraps differently in the field would not fit in its box.
        expect(
          await field.evaluate((el) => el.scrollHeight - el.clientHeight),
        ).toBe(0);
        await page.keyboard.press("Escape");
      }
    });
  }
});
