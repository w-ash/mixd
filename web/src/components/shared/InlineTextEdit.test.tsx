import { act } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it } from "vitest";

import { ApiError } from "#/api/client";
import { Toaster } from "#/components/ui/sonner";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
} from "#/test/test-utils";

import { InlineTextEdit } from "./InlineTextEdit";

/** A name that is saved in order, and logs what was sent. */
function setup({
  initial = "Late Night Drive",
  refuse,
}: {
  initial?: string;
  refuse?: () => Promise<never>;
} = {}) {
  const saves: string[] = [];
  let setValue: (value: string) => void = () => {};
  function Page() {
    const [value, set] = useState(initial);
    setValue = set;
    return (
      <>
        <InlineTextEdit
          value={value}
          label="Playlist name"
          placeholder="Add a name"
          validate={(text) => (text ? undefined : "A name is needed.")}
          onSave={async (text) => {
            saves.push(text);
            await refuse?.();
            setValue(text);
          }}
        />
        <button type="button">Elsewhere</button>
      </>
    );
  }
  const { unmount } = renderWithProviders(<Page />);
  const changeElsewhere = (value: string) => act(() => setValue(value));
  return { user: userEvent.setup(), saves, changeElsewhere, unmount };
}

const text = (name: string) => screen.findByRole("button", { name });
const field = () => screen.getByRole("textbox", { name: "Playlist name" });

describe("InlineTextEdit", () => {
  it("saves on Enter, and gives the focus back to the text", async () => {
    const { user, saves } = setup();

    await user.click(await text("Late Night Drive"));
    await user.type(field(), ", Extended{Enter}");

    expect(await text("Late Night Drive, Extended")).toHaveFocus();
    expect(saves).toEqual(["Late Night Drive, Extended"]);
  });

  it("saves once when the field is left, and leaves the focus alone", async () => {
    const { user, saves } = setup();

    await user.click(await text("Late Night Drive"));
    await user.clear(field());
    await user.type(field(), "  Friday\nKitchen ");
    await user.click(await text("Elsewhere"));

    await text("Friday Kitchen");
    expect(saves).toEqual(["Friday Kitchen"]);
    expect(await text("Elsewhere")).toHaveFocus();
  });

  it("restores on Escape, and saves nothing", async () => {
    const { user, saves } = setup();

    await user.click(await text("Late Night Drive"));
    await user.type(field(), " again{Escape}");

    expect(await text("Late Night Drive")).toHaveFocus();
    expect(saves).toEqual([]);
  });

  it("keeps Escape to itself, so a panel behind it stays open", async () => {
    const { user } = setup();
    const escaped: boolean[] = [];
    const listen = (event: KeyboardEvent) => {
      if (event.key === "Escape") escaped.push(event.defaultPrevented);
    };
    window.addEventListener("keydown", listen);

    await user.click(await text("Late Night Drive"));
    await user.type(field(), "{Escape}");
    window.removeEventListener("keydown", listen);

    expect(escaped).toEqual([true]);
  });

  it("saves nothing when the text did not change", async () => {
    const { user, saves } = setup();

    await user.click(await text("Late Night Drive"));
    await user.keyboard(" {Enter}");

    await text("Late Night Drive");
    expect(saves).toEqual([]);
  });

  it("leaves a name that changed elsewhere alone when nothing was typed", async () => {
    const { user, saves, changeElsewhere } = setup();

    await user.click(await text("Late Night Drive"));
    changeElsewhere("Dawn Drive");
    await user.click(await text("Elsewhere"));

    await text("Dawn Drive");
    expect(saves).toEqual([]);
  });

  it("refuses text that is not valid, and keeps it open", async () => {
    const { user, saves } = setup();

    await user.click(await text("Late Night Drive"));
    await user.clear(field());
    await user.click(await text("Elsewhere"));

    expect(screen.getByRole("alert")).toHaveTextContent("A name is needed.");
    expect(field()).toHaveValue("");
    expect(saves).toEqual([]);
  });

  it("keeps a value that the server refused, with the reason", async () => {
    const { user } = setup({
      refuse: () =>
        Promise.reject(new ApiError(400, "VALIDATION_ERROR", "Too long")),
    });

    await user.click(await text("Late Night Drive"));
    await user.type(field(), "!{Enter}");

    expect(await screen.findByRole("alert")).toHaveTextContent("Too long");
    expect(field()).toHaveValue("Late Night Drive!");
    await waitFor(() => expect(field()).not.toHaveAttribute("readonly"));

    await user.type(field(), "!");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("reports a refusal that comes after the page is left", async () => {
    const answer = Promise.withResolvers<never>();
    const { user, unmount } = setup({ refuse: () => answer.promise });
    await user.click(await text("Late Night Drive"));
    await user.type(field(), "!{Enter}");

    unmount();
    renderWithProviders(<Toaster />);
    answer.reject(new ApiError(400, "VALIDATION_ERROR", "Too long"));

    expect(
      await screen.findByText("Couldn't save the playlist name"),
    ).toBeInTheDocument();
  });

  it("offers its placeholder when there is no text", async () => {
    const { user } = setup({ initial: "" });

    await user.click(await text("Add a name"));

    expect(field()).toHaveValue("");
  });
});
