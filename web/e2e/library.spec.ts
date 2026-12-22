/** The Library's row controls, where only a real layout can tell. */
import { expect, test } from "@playwright/test";

import { populatedApp } from "./fixtures/scenarios";
import { LIBRARY, writableLibrary } from "./fixtures/tracks";
import { expectNothingMoved, openPage } from "./helpers";

for (const [layout, width] of [
  ["cards", 390],
  ["table", 1280],
] as const) {
  test(`row controls move nothing in the ${layout}`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await openPage(page, {
      path: "/library",
      theme: "dark",
      mocks: populatedApp,
    });
    const content = page.locator("h1, article, article button, tr, th, td");

    for (const name of ["Preference for", "More actions for"]) {
      const control = page.getByRole("button", {
        name: `${name} ${LIBRARY[2].title}`,
      });
      await expectNothingMoved(page, content, () => control.hover());
      await expectNothingMoved(page, content, () => control.focus());
      await expectNothingMoved(page, content, async () => {
        await control.click();
        await page.getByRole("menu").waitFor();
      });
      await page.keyboard.press("Escape");
      await page.getByRole("menu").waitFor({ state: "hidden" });
    }
  });
}

test("a click on a menu item leaves no tooltip, and a dialog takes the focus", async ({
  page,
}) => {
  await openPage(page, {
    path: "/library",
    theme: "dark",
    mocks: { ...populatedApp, ...writableLibrary() },
  });
  const [{ title }] = LIBRARY;

  await page.getByRole("button", { name: `Preference for ${title}` }).click();
  await page.getByRole("menuitemradio", { name: /^Yah/ }).click();
  await expect(
    page.getByRole("button", { name: `Preference for ${title}: Yah` }),
  ).toBeFocused();
  await expect(page.getByRole("tooltip")).toHaveCount(0);

  const menuButton = page.getByRole("button", {
    name: `More actions for ${title}`,
  });
  await menuButton.click();
  await page.getByRole("menuitem", { name: "Edit tags…" }).click();
  await expect(page.getByRole("menu")).toHaveCount(0);
  await expect(page.getByPlaceholder("Add a tag…")).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(menuButton).toBeFocused();
});

test("closing a row menu leaves the page where the user scrolled it", async ({
  page,
}) => {
  await openPage(page, {
    path: "/library",
    theme: "dark",
    mocks: populatedApp,
  });

  await page
    .getByRole("button", { name: /^More actions for/ })
    .first()
    .click();
  await page.getByRole("menu").waitFor();
  await page.mouse.move(700, 20);
  await page.mouse.wheel(0, 400);
  await expect.poll(() => page.evaluate(() => scrollY)).toBe(400);
  await page.mouse.click(235, 400);
  await expect(page.getByRole("menu")).toHaveCount(0);

  expect(await page.evaluate(() => scrollY)).toBe(400);
});

for (const [layout, width] of [
  ["cards", 390],
  ["table", 1280],
] as const) {
  test(`selecting a track moves nothing in the ${layout}, and the bar stays in reach`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 844 });
    await openPage(page, {
      path: "/library",
      theme: "dark",
      mocks: populatedApp,
    });
    const bar = page.getByRole("region", { name: "Bulk selection" });

    await expectNothingMoved(
      page,
      page.locator("h1, article, tr"),
      async () => {
        await page
          .getByRole("checkbox", { name: `Select ${LIBRARY[0].title}` })
          .click();
        await bar.waitFor();
      },
    );
    await expect(bar).toBeInViewport({ ratio: 1 });
    await page.evaluate(() => scrollTo(0, 600));
    await expect(bar).toBeInViewport({ ratio: 1 });
  });
}
