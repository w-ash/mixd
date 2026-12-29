import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { renderWithProviders } from "#/test/test-utils";

import { PreferenceMenu } from "./PreferenceMenu";
import { PreferenceToggle } from "./PreferenceToggle";

describe("the five ratings", () => {
  it("stand from best to worst in the toggle, each with its meaning", () => {
    renderWithProviders(<PreferenceToggle value={null} onChange={vi.fn()} />);

    expect(
      screen.getAllByRole("button").map((b) => b.getAttribute("aria-label")),
    ).toEqual([
      "Star — always welcome",
      "Yah — keep in rotation",
      "Hmm — need to listen",
      "Skip — fine, but I don't need this one",
      "Nah — not for me",
    ]);
  });

  it("stand in the same order in the menu, where Skip can be chosen", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    renderWithProviders(
      <PreferenceMenu value="yah" onChange={onChange}>
        <button type="button">Rate</button>
      </PreferenceMenu>,
    );

    await user.click(screen.getByRole("button", { name: "Rate" }));
    expect(
      screen.getAllByRole("menuitemradio").map((item) => item.textContent),
    ).toEqual([
      "Staralways welcome",
      "Yahkeep in rotation",
      "Hmmneed to listen",
      "Skipfine, but I don't need this one",
      "Nahnot for me",
    ]);

    await user.click(screen.getByRole("menuitemradio", { name: /^Skip/ }));
    expect(onChange).toHaveBeenCalledWith("skip");
  });
});
