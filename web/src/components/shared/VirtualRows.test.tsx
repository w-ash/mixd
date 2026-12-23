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
  render(
    <VirtualRows
      ids={IDS}
      as="ul"
      rowHeight={ROW / 16}
      keptId={null}
      renderRow={(index, measureRef) => (
        <li key={IDS[index]} ref={measureRef} data-index={index}>
          {IDS[index]}
        </li>
      )}
    />,
  );
  expect(screen.getByText("Row 1")).toBeInTheDocument();
  expect(screen.queryByText("Row 500")).not.toBeInTheDocument();
  expect(height()).toBe(45_000);

  scrollTo(499 * ROW);
  expect(screen.getByText("Row 500")).toBeInTheDocument();
  expect(screen.queryByText("Row 1")).not.toBeInTheDocument();
  expect(height()).toBe(45_000);
});
