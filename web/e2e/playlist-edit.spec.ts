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

/** The table row or the card of a track. */
const rowOf = (page: Page, title: string) =>
  page
    .locator("tbody > tr, ul > li")
    .filter({ has: trackButton(page, "Reorder", title) });

/** The place of a track, on screen and for a screen reader. */
async function expectPlace(page: Page, title: string, place: number) {
  const row = rowOf(page, title);
  await expect(row.getByRole("cell").nth(2)).toHaveText(String(place));
  // The header is the first row.
  await expect(row).toHaveAttribute("aria-rowindex", String(place + 1));
}

const scrollToEnd = (page: Page) =>
  page.evaluate(() => scrollTo(0, document.documentElement.scrollHeight));

/** Drag a track to a place, and drop it when the page shows that place. */
async function drag(page: Page, title: string, onto: string, place: number) {
  await holdTrack(page, title, onto);
  await expect(rowOf(page, title).getByRole("cell").nth(2)).toHaveText(
    String(place),
  );
  await page.mouse.up();
}

test.describe("Playlist editing", () => {
  test("a drop moves one track, and then the whole selection", async ({
    page,
  }) => {
    const [a, b, c, d] = await openPlaylist(page, 6);

    await drag(page, a, c, 3);
    await expectFirst(page, [b, c, a, d]);

    await page.getByRole("checkbox", { name: `Select ${d}` }).click();
    await page.getByRole("checkbox", { name: `Select ${c}` }).click();
    await drag(page, d, b, 1);
    await expectFirst(page, [c, d, b, a]);

    await page.keyboard.press("Control+z");
    await expectFirst(page, [b, c, a, d]);
  });

  test("a moved row keeps the focus and stays in view", async ({ page }) => {
    const titles = await openPlaylist(page, 1000);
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
    await expectPlace(page, titles[0], 1000);

    await page.keyboard.press("Control+z");
    await expectPlace(page, titles[0], 21);
    await expect(menu).toBeFocused();
  });

  test("a row dragged far past the first screen lands where it is held", async ({
    page,
  }) => {
    const [first] = await openPlaylist(page, 1000);
    const grip = trackButton(page, "Reorder", first);
    const row = rowOf(page, first);
    const number = row.getByRole("cell").nth(2);

    // The page scrolls while the row is held near the bottom edge.
    await grip.hover();
    await page.mouse.down();
    await page.mouse.move(300, 780, { steps: 5 });
    await expect
      .poll(() => page.evaluate(() => scrollY), { timeout: 15_000 })
      .toBeGreaterThan(3000);
    await page.mouse.move(300, 400, { steps: 5 });
    await expect(row).toBeInViewport();
    const landing = Number(await number.textContent());
    expect(landing).toBeGreaterThan(60);

    await page.mouse.up();
    await expectPlace(page, first, landing);
    await expect(row).toBeInViewport();
  });

  test("a row dragged up from the end of a long list stays under the pointer when text is large", async ({
    page,
  }) => {
    await page.addInitScript(() => {
      addEventListener("DOMContentLoaded", () => {
        document.documentElement.style.fontSize = "24px";
      });
    });
    const titles = await openPlaylist(page, 1000);
    const last = titles[999];
    await scrollToEnd(page);
    const row = rowOf(page, last);
    await expect(row).toBeInViewport();

    await trackButton(page, "Reorder", last).hover();
    await page.mouse.down();
    const from = await page.evaluate(() => scrollY);
    await page.mouse.move(300, 20, { steps: 5 });
    await expect
      .poll(() => page.evaluate(() => scrollY), { timeout: 15_000 })
      .toBeLessThan(from - 3000);
    await page.mouse.move(300, 400, { steps: 5 });

    const box = await row.boundingBox();
    expect(Math.abs((box?.y ?? 0) + (box?.height ?? 0) / 2 - 400)).toBeLessThan(
      40,
    );
    await page.mouse.up();
  });

  test("the rows on screen stay still when rows above them are removed", async ({
    page,
  }) => {
    const titles = await openPlaylist(page, 1000);
    for (const title of titles.slice(1, 6)) {
      await page
        .getByRole("checkbox", { name: `Select ${title}`, exact: true })
        .click();
    }
    const watched = rowOf(page, titles[450]);
    await page.evaluate(() => scrollTo(0, 450 * 45));
    await expect(watched).toBeInViewport();
    const before = await watched.boundingBox();

    await page.getByRole("button", { name: "Remove selected" }).click();
    await expect(page.getByRole("table")).toHaveAttribute(
      "aria-rowcount",
      "996",
    );
    const after = await watched.boundingBox();
    expect(Math.abs((after?.y ?? 0) - (before?.y ?? 0))).toBeLessThan(2);
  });

  test("a selection holds tracks that are off the screen", async ({ page }) => {
    const titles = await openPlaylist(page, 1000);
    const last = titles[999];
    const select = (title: string) =>
      page.getByRole("checkbox", { name: `Select ${title}`, exact: true });

    await select(titles[1]).click();
    await scrollToEnd(page);
    await select(last).click();
    await expect(page.getByText("2 selected")).toBeVisible();
    await trackButton(page, "More actions for", last).press("Enter");
    await page
      .getByRole("menuitem", { name: "Move 2 tracks to top" })
      .press("Enter");
    await expectFirst(page, [titles[1], last, titles[0], titles[2]]);

    await page.getByRole("checkbox", { name: "Select all tracks" }).click();
    await expect(page.getByText("1000 selected")).toBeVisible();
    await scrollToEnd(page);
    await expect(select(titles[998])).toBeChecked();
    await page.getByRole("button", { name: "Remove selected" }).click();
    await expect(page.getByText("This playlist is empty")).toBeVisible();
    await page.keyboard.press("Control+z");
    await expect(page.getByRole("table")).toHaveAttribute(
      "aria-rowcount",
      "1001",
    );
  });

  test("the columns stay still while a long list scrolls, and going back returns to the same row", async ({
    page,
  }) => {
    const titles = await openPlaylist(page, 1000);
    const columns = () =>
      page
        .getByRole("columnheader")
        .evaluateAll((heads) =>
          heads.map((el) => el.getBoundingClientRect().x),
        );
    const atTop = await columns();

    await scrollToEnd(page);
    expect(await columns()).toEqual(atTop);
    await expectPlace(page, titles[999], 1000);

    const link = page.getByRole("link", { name: titles[990], exact: true });
    const y = async () => (await link.boundingBox())?.y ?? Number.NaN;
    const before = await y();
    // More than once, because an error of 1 px must not add up.
    for (let visit = 0; visit < 3; visit++) {
      await link.click();
      await expect(page).toHaveURL(/\/library\//);
      await page.goBack();
      await expect
        .poll(async () => Math.abs((await y()) - before))
        .toBeLessThanOrEqual(1);
    }
  });

  test("a phone shows each card of a long list, and its place", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    const titles = await openPlaylist(page, 1000);
    const card = rowOf(page, titles[999]);

    await scrollToEnd(page);
    await expect(card).toBeInViewport();
    await expect(card).toHaveAttribute("aria-posinset", "1000");
    await expect(card).toHaveAttribute("aria-setsize", "1000");

    const menu = trackButton(page, "More actions for", titles[999]);
    await menu.press("Enter");
    await page.getByRole("menuitem", { name: "Move to top" }).press("Enter");
    await expect(menu).toBeFocused();
    await expect(card).toBeInViewport();
    await expect(card).toHaveAttribute("aria-posinset", "1");
  });

  test("a row carried by keyboard moves one place at a time while the page scrolls", async ({
    page,
  }) => {
    const [first] = await openPlaylist(page, 120);
    const grip = trackButton(page, "Reorder", first);
    const row = rowOf(page, first);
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
    // dnd-kit listens for the arrow keys one task later.
    await page.evaluate(() => new Promise((resolve) => setTimeout(resolve)));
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

    // Fast steps are not lost, and the row stays when its old place is far away.
    for (let step = 4; step <= 63; step++) {
      await page.keyboard.press("ArrowDown");
      await expect(row.locator("td").nth(2)).toHaveText(String(step + 1));
    }
    await page.keyboard.press("Space");
    await expectPlace(page, first, 64);
    await expect(grip).toBeFocused();
    await expect(grip).toBeInViewport();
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
