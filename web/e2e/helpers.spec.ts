import { expect, type Page, test } from "@playwright/test";

import {
  expectAccessible,
  expectNoSideScroll,
  expectNothingMoved,
  openPage,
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

  test("a check waits for a workflow graph that is still zooming", async ({
    page,
  }) => {
    await show(page, '<p class="react-flow__viewport">Graph</p>');
    // One second of zoom, driven by script as React Flow drives it.
    await page.evaluate(() => {
      const graph = document.querySelector<HTMLElement>(
        ".react-flow__viewport",
      );
      let step = 0;
      const timer = setInterval(() => {
        step += 1;
        graph?.setAttribute("style", `margin-left: ${step * 10}px`);
        if (step === 20) clearInterval(timer);
      }, 50);
    });
    const graph = page.locator(".react-flow__viewport");

    // The first measurement must already see the zoom's last position.
    await expectNothingMoved(page, graph, () =>
      expect(graph).toHaveAttribute("style", "margin-left: 200px"),
    );
  });
});

test("openPage fails on an API call that has no mock", async ({ page }) => {
  await expect(
    openPage(page, { path: "/settings/tags", theme: "dark", mocks: {} }),
  ).rejects.toThrow(/GET \/tags/);
});

test("openPage waits for a request that follows slow rendering", async ({
  page,
}) => {
  // The clock is fixed, so an event's own timestamp measures the time.
  const body = `<script>
    setTimeout(() => {
      const now = () => new Event("tick").timeStamp;
      const end = now() + 1500;
      while (now() < end);
      fetch("/api/v1/tags");
    }, 50);
  </script>`;
  await page.route("**/slow", (route) =>
    route.fulfill({ contentType: "text/html", body }),
  );

  await expect(
    openPage(page, { path: "/slow", theme: "dark", mocks: {} }),
  ).rejects.toThrow(/GET \/tags/);
});
