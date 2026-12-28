import { Pencil } from "lucide-react";
import type { FormEvent } from "react";
import { Link } from "react-router";
import { describe, expect, it, vi } from "vitest";

import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
} from "#/test/test-utils";

import { IconButton } from "./icon-button";

describe("IconButton", () => {
  it("shows its name to the keyboard as a tooltip, without repeating it as a description", async () => {
    renderWithProviders(
      <IconButton label="Rename tag">
        <Pencil />
      </IconButton>,
    );
    const button = screen.getByRole("button", { name: "Rename tag" });

    await userEvent.tab();
    expect(button).toHaveFocus();
    expect(await screen.findByRole("tooltip")).toHaveTextContent("Rename tag");
    expect(button).not.toHaveAccessibleDescription();
  });

  it("describes the button with the extra tooltip words", async () => {
    renderWithProviders(
      <IconButton label="Send" tooltip="Add your API key first">
        <Pencil />
      </IconButton>,
    );

    await userEvent.tab();
    await screen.findByRole("tooltip");
    expect(
      screen.getByRole("button", { name: "Send" }),
    ).toHaveAccessibleDescription("Add your API key first");
  });

  it("ignores clicks while pending, keeps the focus, and does not submit", async () => {
    const onClick = vi.fn();
    const onSubmit = vi.fn((event: FormEvent) => event.preventDefault());
    renderWithProviders(
      <form onSubmit={onSubmit}>
        <IconButton label="Save" type="submit" pending onClick={onClick}>
          <Pencil />
        </IconButton>
      </form>,
    );
    const button = screen.getByRole("button", { name: "Save", busy: true });

    await userEvent.click(button);
    expect(onClick).not.toHaveBeenCalled();
    expect(onSubmit).not.toHaveBeenCalled();
    expect(button).toHaveFocus();
  });

  it("does nothing while it can't work, and says why to a tap and the keyboard", async () => {
    const onClick = vi.fn();
    renderWithProviders(
      <IconButton
        label="Next"
        disabledReason="No device is active."
        onClick={onClick}
      >
        <Pencil />
      </IconButton>,
    );
    const button = screen.getByRole("button", { name: "Next" });
    expect(button).toHaveAttribute("aria-disabled", "true");
    expect(button).toHaveAccessibleDescription("No device is active.");

    await userEvent.pointer({ keys: "[TouchA]", target: button });
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      "No device is active.",
    );
    await userEvent.pointer({ keys: "[TouchA]", target: document.body });
    await waitFor(() =>
      expect(screen.queryByRole("tooltip")).not.toBeInTheDocument(),
    );

    button.blur();
    await userEvent.tab();
    expect(button).toHaveFocus();
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      "No device is active.",
    );
    await userEvent.keyboard("{Enter}");
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
    expect(onClick).not.toHaveBeenCalled();
  });

  it("renders a link with the label as its name", () => {
    renderWithProviders(
      <IconButton label="Edit workflow" asChild>
        <Link to="/workflows/1/edit">
          <Pencil />
        </Link>
      </IconButton>,
    );

    expect(screen.getByRole("link", { name: "Edit workflow" })).toHaveAttribute(
      "href",
      "/workflows/1/edit",
    );
  });
});
