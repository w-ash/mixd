import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, useLocation, useNavigate } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { useFilterState } from "./useFilterState";
import { usePagination } from "./usePagination";

function wrapper(initialUrl: string) {
  return ({ children }: { children: ReactNode }) => (
    <MemoryRouter initialEntries={[initialUrl]}>{children}</MemoryRouter>
  );
}

describe("useFilterState", () => {
  it("setFilter writes ?key=value and clears the page param", () => {
    const { result } = renderHook(() => useFilterState(), {
      wrapper: wrapper("/library?page=3"),
    });

    act(() => result.current.setFilter("preference", "star"));

    expect(result.current.searchParams.get("preference")).toBe("star");
    expect(result.current.searchParams.get("page")).toBeNull();
  });

  it("setMultiFilter replaces the full set of values for a repeating param", () => {
    const { result } = renderHook(() => useFilterState(), {
      wrapper: wrapper("/library?tag=mood:chill&tag=energy:low&page=2"),
    });

    act(() => result.current.setMultiFilter("tag", ["mood:upbeat"]));

    expect(result.current.searchParams.getAll("tag")).toEqual(["mood:upbeat"]);
    expect(result.current.searchParams.get("page")).toBeNull();
  });

  it("clearAll empties the search params", () => {
    const { result } = renderHook(() => useFilterState(), {
      wrapper: wrapper("/library?preference=star&tag=mood:chill&page=2"),
    });

    act(() => result.current.clearAll());

    expect(result.current.searchParams.toString()).toBe("");
  });

  it("keeps the earlier write when two writes share a render", () => {
    const { result } = renderHook(
      () => ({ filters: useFilterState(), pages: usePagination() }),
      { wrapper: wrapper("/plays?page=4") },
    );

    act(() => {
      result.current.filters.setFilter("from", "2026-01-01");
      result.current.filters.setMultiFilter("tag", ["a", "b"]);
      result.current.pages.setPage(2);
    });

    expect(result.current.filters.searchParams.toString()).toBe(
      "from=2026-01-01&tag=a&tag=b&page=2",
    );
  });

  it("starts from the new URL after a navigation that it did not make", () => {
    const { result } = renderHook(
      () => ({ filters: useFilterState(), navigate: useNavigate() }),
      { wrapper: wrapper("/plays") },
    );
    act(() => result.current.filters.setFilter("from", "2026-01-01"));
    act(() => result.current.navigate("/plays"));

    act(() => result.current.filters.setFilter("to", "2026-02-01"));

    expect(result.current.filters.searchParams.toString()).toBe(
      "to=2026-02-01",
    );
  });

  it("keeps the filters and the way back of a link that opened the page since", () => {
    const { result } = renderHook(
      () => ({
        filters: useFilterState(),
        navigate: useNavigate(),
        location: useLocation(),
      }),
      { wrapper: wrapper("/library?liked=false") },
    );
    const state = { from: "/artists?favorites=1" };
    act(() => result.current.navigate("/library?liked=true", { state }));

    act(() => result.current.filters.setMultiFilter("tag", ["a"]));
    expect(result.current.location.search).toBe("?liked=true&tag=a");

    act(() => result.current.filters.clearAll());
    expect(result.current.location.search).toBe("");
    expect(result.current.location.state).toEqual(state);
  });

  it("setFilters writes both keys and clears the page param", () => {
    const { result } = renderHook(() => useFilterState(), {
      wrapper: wrapper("/plays?page=4"),
    });

    act(() =>
      result.current.setFilters({ from: "2026-01-01", to: "2026-02-01" }),
    );

    expect(result.current.searchParams.get("from")).toBe("2026-01-01");
    expect(result.current.searchParams.get("to")).toBe("2026-02-01");
    expect(result.current.searchParams.get("page")).toBeNull();
  });

  it("setFilters sets and deletes in the same call", () => {
    const { result } = renderHook(() => useFilterState(), {
      wrapper: wrapper("/library?min_plays=10&liked=true"),
    });

    act(() =>
      result.current.setFilters({ min_plays: null, never_played: "true" }),
    );

    expect(result.current.searchParams.get("min_plays")).toBeNull();
    expect(result.current.searchParams.get("never_played")).toBe("true");
    expect(result.current.searchParams.get("liked")).toBe("true");
  });

  it("setFilters treats an empty string as a delete", () => {
    const { result } = renderHook(() => useFilterState(), {
      wrapper: wrapper("/library?q=abc&liked=true"),
    });

    act(() => result.current.setFilters({ q: "", liked: null }));

    expect(result.current.searchParams.toString()).toBe("");
  });

  it("fires onMutate before each write", () => {
    const onMutate = vi.fn();
    const { result } = renderHook(() => useFilterState({ onMutate }), {
      wrapper: wrapper("/library?page=3"),
    });

    act(() => result.current.setFilter("liked", "true"));
    act(() => result.current.setMultiFilter("tag", ["a"]));
    act(() => result.current.clearAll());

    expect(onMutate).toHaveBeenCalledTimes(3);
  });

  it("keeps the link state on every write, so a back link still works", () => {
    const state = { from: "/artists?favorites=1" };
    const { result } = renderHook(
      () => ({ filters: useFilterState(), location: useLocation() }),
      {
        wrapper: ({ children }) => (
          <MemoryRouter initialEntries={[{ pathname: "/library", state }]}>
            {children}
          </MemoryRouter>
        ),
      },
    );

    act(() => result.current.filters.setFilter("liked", "true"));
    expect(result.current.location.state).toEqual(state);
    act(() => result.current.filters.setMultiFilter("tag", ["a"]));
    expect(result.current.location.state).toEqual(state);
    act(() => result.current.filters.clearAll());
    expect(result.current.location.state).toEqual(state);
  });
});
