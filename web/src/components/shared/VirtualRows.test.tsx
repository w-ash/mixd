import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { VirtualRows } from "./VirtualRows";

const ROW = 45;
const IDS = Array.from({ length: 1000 }, (_, i) => `Row ${i + 1}`);

// jsdom has no layout: every row is as high as the estimate, on a 768 px screen.
beforeEach(() => {
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(
    () => ({ top: -window.scrollY, height: ROW }) as DOMRect,
  );
});
afterEach(() => {
  vi.restoreAllMocks();
  window.scrollY = 0;
});

const list = (ids: string[], keptId: string | null = null) => (
  <VirtualRows
    ids={ids}
    as="ul"
    rowHeight={ROW}
    keptId={keptId}
    renderRow={(index, measureRef) => (
      <li key={ids[index]} ref={measureRef} data-index={index}>
        {ids[index]}
      </li>
    )}
  />
);

const scrollTo = (y: number) =>
  act(() => {
    window.scrollY = y;
    window.dispatchEvent(new Event("scroll"));
  });

/** The height of the rows and of the spaces that stand for the others. */
const height = () =>
  [...screen.getByRole("list").children].reduce(
    (sum, li) =>
      sum + (Number.parseFloat((li as HTMLElement).style.height) || ROW),
    0,
  );

it("renders the rows near the screen, and the height of them all", () => {
  render(list(IDS));
  expect(screen.getByText("Row 1")).toBeInTheDocument();
  expect(screen.queryByText("Row 500")).not.toBeInTheDocument();
  expect(height()).toBe(45_000);

  scrollTo(499 * ROW);
  expect(screen.getByText("Row 500")).toBeInTheDocument();
  expect(screen.queryByText("Row 1")).not.toBeInTheDocument();
  expect(height()).toBe(45_000);
});

it("keeps the element of the row in use when it scrolls away and when it moves", () => {
  const { rerender } = render(list(IDS, "Row 1"));
  const row = screen.getByText("Row 1");

  scrollTo(499 * ROW);
  expect(screen.getByText("Row 1")).toBe(row);
  expect(height()).toBe(45_000);

  rerender(list([...IDS.slice(1), "Row 1"], "Row 1"));
  expect(screen.getByText("Row 1")).toBe(row);
  expect(screen.getByRole("list").lastElementChild).toBe(row);
  expect(height()).toBe(45_000);
});
