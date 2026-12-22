import { describe, expect, it } from "vitest";

import { renderWithProviders, screen, userEvent } from "#/test/test-utils";

import { useAnnounce } from "./useAnnounce";

function Mover() {
  const announce = useAnnounce();
  return (
    <button
      type="button"
      onClick={() => {
        announce("Moved to position 3");
        announce("Moved to position 3");
        announce("Order saved");
      }}
    >
      Move
    </button>
  );
}

describe("useAnnounce", () => {
  it("adds a node for every message, repeats and messages sent together included", async () => {
    renderWithProviders(<Mover />);

    await userEvent.click(screen.getByRole("button", { name: "Move" }));

    const region = document.querySelector("[aria-live='polite']");
    expect([...(region?.children ?? [])].map((n) => n.textContent)).toEqual([
      "Moved to position 3",
      "Moved to position 3",
      "Order saved",
    ]);
  });
});
