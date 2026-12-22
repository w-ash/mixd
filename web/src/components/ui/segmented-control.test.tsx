import { useState } from "react";
import { describe, expect, it } from "vitest";

import { renderWithProviders, screen, userEvent } from "#/test/test-utils";

import { SegmentedControl } from "./segmented-control";

const OPTIONS = [
  { value: "all", label: "All", count: 1240 },
  { value: "liked", label: "Liked" },
  { value: "rated", label: "Rated" },
] as const;

function Harness({ label }: { label: string }) {
  const [value, setValue] = useState<"all" | "liked" | "rated">("all");
  return (
    <SegmentedControl
      label={label}
      options={OPTIONS}
      value={value}
      onValueChange={setValue}
    />
  );
}

describe("SegmentedControl", () => {
  it("is one tab stop whose choice moves with the arrow keys", async () => {
    renderWithProviders(<Harness label="Show" />);
    expect(screen.getByRole("group", { name: "Show" })).toBeInTheDocument();

    await userEvent.tab();
    expect(screen.getByRole("radio", { name: "All 1,240" })).toHaveFocus();
    await userEvent.keyboard("{ArrowRight}");

    const liked = screen.getByRole("radio", { name: "Liked" });
    expect(liked).toBeChecked();
    expect(liked).toHaveFocus();
    await userEvent.tab();
    expect(document.body).toHaveFocus();
  });

  it("keeps two controls on a page apart", async () => {
    renderWithProviders(
      <>
        <Harness label="First" />
        <Harness label="Second" />
      </>,
    );

    await userEvent.click(screen.getAllByRole("radio", { name: "Rated" })[1]);
    expect(
      screen
        .getAllByRole("radio", { checked: true })
        .map((radio) => radio.getAttribute("value")),
    ).toEqual(["all", "rated"]);
  });
});
