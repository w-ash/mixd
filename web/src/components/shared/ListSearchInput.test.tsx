import { act, fireEvent, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Link } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useListFilters } from "#/hooks/useListFilters";
import { renderWithProviders } from "#/test/test-utils";

import { ListSearchInput } from "./ListSearchInput";

function setup(initial: string) {
  const onChange = vi.fn();
  const box = (value: string) => (
    <ListSearchInput
      value={value}
      onChange={onChange}
      placeholder="Search things..."
      ariaLabel="Search things"
    />
  );
  const { rerender, unmount } = renderWithProviders(box(initial));
  const input = screen.getByRole("searchbox", { name: "Search things" });
  return {
    onChange,
    unmount,
    input,
    enter: (text: string) =>
      fireEvent.change(input, { target: { value: text } }),
    /** Render with the search text that the page now has. */
    apply: (value: string) => rerender(box(value)),
  };
}

const LABELS = { name: "Name" };
const DEFAULT_SORT = { field: "name", dir: "asc" } as const;

/** A list page and the sidebar link to it. */
function ListPage() {
  const list = useListFilters({
    sortLabels: LABELS,
    defaultSort: DEFAULT_SORT,
  });
  return (
    <>
      <Link to="/things">Things</Link>
      <button type="button" onClick={() => list.setParam("liked", "true")}>
        Liked
      </button>
      <ListSearchInput
        value={list.searchInput}
        onChange={list.setSearch}
        placeholder="Search things..."
        ariaLabel="Search things"
      />
    </>
  );
}

describe("ListSearchInput on a page", () => {
  it("empties when a link to the unfiltered list overtakes the search", () => {
    renderWithProviders(<ListPage />);
    const input = screen.getByRole("searchbox");
    fireEvent.change(input, { target: { value: "eno" } });

    act(() => {
      fireEvent.blur(input);
      fireEvent.click(screen.getByRole("link", { name: "Things" }));
    });

    expect(input).toHaveValue("");
  });

  it("keeps waiting text when another filter changes", () => {
    renderWithProviders(<ListPage />);
    const input = screen.getByRole("searchbox");
    fireEvent.change(input, { target: { value: "eno" } });

    fireEvent.click(screen.getByRole("button", { name: "Liked" }));

    expect(input).toHaveValue("eno");
  });
});

describe("ListSearchInput", () => {
  it("clears at once on Escape", async () => {
    const { onChange, input } = setup("abc");
    input.focus();
    await userEvent.keyboard("{Escape}");
    expect(input).toHaveValue("");
    expect(onChange).toHaveBeenCalledExactlyOnceWith("");
  });

  it("ignores Escape on an empty box", async () => {
    const { onChange, input } = setup("");
    input.focus();
    await userEvent.keyboard("{Escape}");
    expect(onChange).not.toHaveBeenCalled();
  });

  it("offers a clear button while there is text, and keeps the focus in the box", async () => {
    const { onChange, input } = setup("abc");
    await userEvent.click(
      screen.getByRole("button", { name: "Clear search text" }),
    );

    expect(onChange).toHaveBeenCalledExactlyOnceWith("");
    expect(input).toHaveValue("");
    expect(input).toHaveFocus();
    expect(
      screen.queryByRole("button", { name: "Clear search text" }),
    ).not.toBeInTheDocument();
  });

  it("takes the focus when / is pressed on the page, and stays empty", async () => {
    const { input } = setup("");
    await userEvent.keyboard("/");
    expect(input).toHaveFocus();
    expect(input).toHaveValue("");
  });

  it("types a slash when the box has the focus", async () => {
    const { input } = setup("");
    await userEvent.type(input, "/");
    expect(input).toHaveValue("/");
  });
});

describe("ListSearchInput delay", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });
  const pause = (ms: number) => act(() => vi.advanceTimersByTime(ms));

  it("shows typed text at once and reports it once, after a pause", () => {
    const { onChange, input, enter } = setup("");
    enter("ni");
    pause(199);
    enter("night");
    expect(input).toHaveValue("night");
    pause(199);
    expect(onChange).not.toHaveBeenCalled();

    pause(1);
    expect(onChange).toHaveBeenCalledExactlyOnceWith("night");
  });

  it("reports the text at once on Enter, and not again after the pause", () => {
    const { onChange, input, enter } = setup("");
    enter("eno");
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onChange).toHaveBeenCalledExactlyOnceWith("eno");
    pause(1000);
    expect(onChange).toHaveBeenCalledOnce();
  });

  it("reports the text at once when the focus leaves the box", () => {
    const { onChange, input, enter } = setup("");
    enter("eno");
    fireEvent.blur(input);
    expect(onChange).toHaveBeenCalledExactlyOnceWith("eno");
  });

  it("follows a search text that comes from elsewhere, and drops waiting text", () => {
    const { onChange, input, enter, apply } = setup("night");
    enter("nights");
    apply("day");
    expect(input).toHaveValue("day");
    pause(1000);
    fireEvent.blur(input);
    expect(onChange).not.toHaveBeenCalled();
  });

  it("does not search for text that was cleared before the pause", () => {
    const { onChange, enter } = setup("night");
    enter("nights");
    enter("");
    pause(1000);
    expect(onChange).toHaveBeenCalledExactlyOnceWith("");
  });

  it("reports nothing when the focus leaves unchanged text", () => {
    const { onChange, input } = setup("night");
    fireEvent.blur(input);
    expect(onChange).not.toHaveBeenCalled();
  });

  it("reports a text once when Enter and leaving both come before it shows", () => {
    const { onChange, input, enter } = setup("day");
    enter("night");
    fireEvent.keyDown(input, { key: "Enter" });
    fireEvent.blur(input);
    expect(onChange).toHaveBeenCalledExactlyOnceWith("night");
  });

  it("follows Back to a text that it reported earlier", () => {
    const { input, enter, apply } = setup("");
    for (const text of ["ni", "night"]) {
      enter(text);
      pause(200);
      apply(text);
    }
    apply("ni");
    expect(input).toHaveValue("ni");
  });

  it("keeps newer typing when its own earlier text comes back", () => {
    const { input, enter, apply } = setup("");
    enter("ni");
    pause(200);
    enter("nig");
    apply("ni");
    expect(input).toHaveValue("nig");
  });

  it("reports nothing after it leaves the page", () => {
    const { onChange, enter, unmount } = setup("");
    enter("ni");
    unmount();
    pause(1000);
    expect(onChange).not.toHaveBeenCalled();
  });
});
