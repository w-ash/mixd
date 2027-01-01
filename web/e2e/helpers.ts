/** Page setup and the design checks that every spec shares. */
import AxeBuilder from "@axe-core/playwright";
import { expect, type Locator, type Page } from "@playwright/test";

import type { UserSettingsResponse } from "../src/api/generated/model";
import { FIXED_NOW } from "./fixtures/atoms";
import { type ApiMocks, installApi, json } from "./fixtures/route-mock";

export const THEMES = ["light", "dark"] as const;
type Theme = (typeof THEMES)[number];

/**
 * Wait for fonts, for every animation that ends (spinners never do), and for a
 * workflow graph, which computes its layout and then zooms to fit in script.
 */
async function settleRendering(page: Page) {
  await page.evaluate(async () => {
    await document.fonts.ready;
    const finite = document
      .getAnimations()
      .filter((a) => a.effect?.getComputedTiming().endTime !== Infinity);
    await Promise.allSettled(finite.map((animation) => animation.finished));
  });
  await page
    .getByText("Computing layout...")
    .first()
    .waitFor({ state: "hidden" });
  await expect
    .poll(() =>
      page.evaluate(async () => {
        const graph = document.querySelector(".react-flow__viewport");
        const zoom = graph?.getAttribute("style");
        if (graph) await new Promise((resolve) => setTimeout(resolve, 300));
        return zoom === graph?.getAttribute("style");
      }),
    )
    .toBe(true);
}

/**
 * Open `path` against mocked data at the fixed clock, and settle it.
 *
 * The theme travels in `/settings`: ThemeProvider adopts the server's
 * `theme_mode` over its stored default, so the media query alone changes
 * nothing. Returns `settle`, to call again after an interaction. Both fail on a
 * call that has no mock; to expect a 404, mock it with `errorRes`.
 */
export async function openPage(
  page: Page,
  { path, theme, mocks }: { path: string; theme: Theme; mocks: ApiMocks },
) {
  await page.clock.setFixedTime(FIXED_NOW);
  const api = await installApi(page, {
    "GET /settings": json({
      theme_mode: theme,
      like_means: { apple: "yah", lastfm: "star", spotify: "yah" },
    } satisfies UserSettingsResponse),
    ...mocks,
  });
  const settle = async () => {
    await api.idle();
    expect(api.unmocked, "API calls with no mock").toEqual([]);
    await settleRendering(page);
  };
  await page.goto(path);
  await settle();
  return settle;
}

/** Fail on every serious or critical axe finding. */
export async function expectAccessible(page: Page) {
  await settleRendering(page);
  const { violations } = await new AxeBuilder({ page }).analyze();
  const findings = violations
    .filter(({ impact }) => impact === "serious" || impact === "critical")
    .flatMap(({ id, impact, nodes }) =>
      nodes.map(
        ({ target, any, all, none }) =>
          `${impact} ${id}: ${target.join(" ")} — ${[...any, ...all, ...none][0]?.message}`,
      ),
    );
  expect(findings, "serious or critical axe findings").toEqual([]);
}

/**
 * Fail when the page, or any part of it, scrolls sideways. A table that is wider
 * than its scroll container hides its last columns, so it counts too. A named
 * region that the keyboard can reach is meant to scroll, so it does not.
 */
export async function expectNoSideScroll(page: Page) {
  const scrollers = await page.evaluate(() =>
    [...document.querySelectorAll("*")]
      .filter((el) => {
        const scrolls =
          el === document.scrollingElement ||
          /auto|scroll/.test(getComputedStyle(el).overflowX);
        const isMeantTo = el.matches(
          '[role="region"][aria-label][tabindex="0"]',
        );
        return scrolls && !isMeantTo && el.scrollWidth > el.clientWidth + 1;
      })
      .map((el) => {
        const name = [el.tagName.toLowerCase(), ...el.classList].join(".");
        return `${name} hides ${el.scrollWidth - el.clientWidth}px`;
      }),
  );
  expect(scrollers, "regions that scroll sideways").toEqual([]);
}

/**
 * Run `action`, and fail if a located element moves or resizes by more than 1 px.
 *
 * Boxes are in page coordinates. Playwright scrolls to reach a click target, and
 * the browser scrolls to hide a layout shift; neither changes the result.
 */
export async function expectNothingMoved(
  page: Page,
  locator: Locator,
  action: () => Promise<unknown>,
) {
  const measure = async () => {
    await settleRendering(page);
    return locator.evaluateAll((elements) =>
      elements.map((el) => {
        const { x, y, width, height } = el.getBoundingClientRect();
        return { x: x + scrollX, y: y + scrollY, width, height };
      }),
    );
  };

  const before = await measure();
  expect(before.length, "elements to watch").toBeGreaterThan(0);
  await action();
  const after = await measure();
  expect(after.length, "watched elements after the action").toBe(before.length);

  const moved = before.flatMap((box, i) =>
    (["x", "y", "width", "height"] as const)
      .filter((side) => Math.abs(after[i][side] - box[side]) > 1)
      .map((side) => `element ${i}: ${side} ${box[side]} → ${after[i][side]}`),
  );
  expect(moved, "elements that moved").toEqual([]);
}
