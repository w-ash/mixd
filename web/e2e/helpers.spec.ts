import { expect, type Page, test } from "@playwright/test";

import {
  expectAccessible,
  expectNoSideScroll,
  expectNothingMoved,
} from "./helpers";

/** A check that never fails is worse than none, so each one meets a bad page. */
test.describe("Design checks", () => {
  const show = (page: Page, body: string) =>
    page.setContent(
      `<!doctype html><html lang="en"><title>Page</title><main>${body}</main>`,
    );

  test("expectAccessible fails on text too faint to read", async ({ page }) => {
    await show(page, '<p style="color:#000">Readable</p>');
    await expectAccessible(page);

    await show(page, '<p style="color:#ddd">Faint</p>');
    await expect(expectAccessible(page)).rejects.toThrow(/color-contrast/);
  });

  test("expectNoSideScroll fails on a wide page and on a wide region", async ({
    page,
  }) => {
    const wide = '<div style="width:3000px">Wide</div>';
    await show(page, `<div style="overflow-x:hidden">${wide}</div>`);
    await expectNoSideScroll(page);

    await show(page, wide);
    await expect(expectNoSideScroll(page)).rejects.toThrow(/html hides/);

    await show(page, `<div style="overflow-x:auto">${wide}</div>`);
    await expect(expectNoSideScroll(page)).rejects.toThrow(/div hides/);
  });

  test("expectNothingMoved fails when a row shifts or disappears", async ({
    page,
  }) => {
    await show(page, '<p id="bar" hidden>Bar</p><p class="row">Row</p>');
    const rows = page.locator(".row");
    const run = (script: string) => () => page.evaluate(script);

    await expectNothingMoved(
      page,
      rows,
      run('document.querySelector(".row").style.color = "red"'),
    );
    await expect(
      expectNothingMoved(
        page,
        rows,
        run('document.getElementById("bar").hidden = false'),
      ),
    ).rejects.toThrow(/element 0: y/);
    await expect(
      expectNothingMoved(
        page,
        rows,
        run('document.querySelector(".row").remove()'),
      ),
    ).rejects.toThrow(/watched elements/);
  });
});
