import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { BulkSelectionBar } from "./BulkSelectionBar";

describe("BulkSelectionBar", () => {
  it("renders the count, the caller's actions, and Clear", async () => {
    const onClear = vi.fn();
    render(
      <BulkSelectionBar count={3} onClear={onClear}>
        <button type="button">Add tags</button>
      </BulkSelectionBar>,
    );

    const bar = screen.getByRole("region", { name: "Bulk selection" });
    expect(bar).toHaveTextContent("3 selected");
    expect(screen.getByRole("button", { name: "Add tags" })).toBeVisible();

    await userEvent.click(
      screen.getByRole("button", { name: "Clear selection" }),
    );
    expect(onClear).toHaveBeenCalledOnce();
  });

  it("renders nothing when nothing is selected", () => {
    const { container } = render(
      <BulkSelectionBar count={0} onClear={vi.fn()} />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
