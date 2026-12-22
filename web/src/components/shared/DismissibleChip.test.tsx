import { describe, expect, it, vi } from "vitest";
import { renderWithProviders, screen, userEvent } from "#/test/test-utils";

import { DismissibleChip } from "./DismissibleChip";

describe("DismissibleChip", () => {
  it("renders the label", () => {
    renderWithProviders(<DismissibleChip label="mood:chill" />);
    expect(screen.getByText("mood:chill")).toBeInTheDocument();
  });

  it("omits the remove button when onRemove is not provided", () => {
    renderWithProviders(<DismissibleChip label="read-only" />);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("renders a remove button when onRemove is provided", async () => {
    const onRemove = vi.fn();
    renderWithProviders(
      <DismissibleChip label="mood:chill" onRemove={onRemove} />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Remove mood:chill" }),
    );
    expect(onRemove).toHaveBeenCalledTimes(1);
  });

  it("applies font-mono when fontVariant='mono'", () => {
    renderWithProviders(<DismissibleChip label="abc123" fontVariant="mono" />);
    // The label span sits directly inside the badge.
    expect(screen.getByText("abc123").parentElement).toHaveClass("font-mono");
  });

  it("does NOT apply font-mono when fontVariant is 'display' (default)", () => {
    const { container } = renderWithProviders(
      <DismissibleChip label="Liked" />,
    );
    expect(container.querySelector(".font-mono")).toBeNull();
  });

  it("honors a custom ariaRemoveLabel", () => {
    renderWithProviders(
      <DismissibleChip
        label="Starred"
        onRemove={vi.fn()}
        ariaRemoveLabel="Clear preference filter"
      />,
    );
    expect(
      screen.getByRole("button", { name: "Clear preference filter" }),
    ).toBeInTheDocument();
  });
});
