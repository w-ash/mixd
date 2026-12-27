import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { DirectionChooser } from "./DirectionChooser";

describe("DirectionChooser", () => {
  it("renders both directions leading with what gets overwritten", () => {
    render(
      <DirectionChooser
        value="pull"
        onChange={() => {}}
        connectorLabel="Spotify"
        canPush
      />,
    );
    expect(
      screen.getByText("Spotify → Mixd (replaces Mixd)"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Mixd → Spotify (replaces Spotify)"),
    ).toBeInTheDocument();
  });

  it("marks the selected direction checked", () => {
    render(
      <DirectionChooser
        value="push"
        onChange={() => {}}
        connectorLabel="Spotify"
        canPush
      />,
    );
    expect(screen.getByRole("radio", { name: /Mixd → Spotify/ })).toBeChecked();
    expect(
      screen.getByRole("radio", { name: /Spotify → Mixd/ }),
    ).not.toBeChecked();
  });

  it("calls onChange with the picked direction", async () => {
    const onChange = vi.fn();
    render(
      <DirectionChooser
        value="pull"
        onChange={onChange}
        connectorLabel="Spotify"
        canPush
      />,
    );
    await userEvent.click(
      screen.getByRole("radio", { name: /Mixd → Spotify/ }),
    );
    expect(onChange).toHaveBeenCalledWith("push");
  });

  it("offers only pull, and says why, where mixd can't push", () => {
    render(
      <DirectionChooser
        value="pull"
        onChange={() => {}}
        connectorLabel="Apple Music"
        canPush={false}
      />,
    );
    expect(screen.getAllByRole("radio")).toHaveLength(1);
    expect(
      screen.getByRole("radio", { name: /Apple Music → Mixd/ }),
    ).toBeChecked();
    expect(
      screen.getByText(
        "Apple Music can take new songs, but mixd can't keep a playlist there equal to this one.",
      ),
    ).toBeInTheDocument();
  });
});
