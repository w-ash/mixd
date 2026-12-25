import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, useNavigate } from "react-router";
import { describe, expect, it } from "vitest";

import { useArtistFilters } from "./useArtistFilters";

function wrapper(initialUrl: string) {
  return ({ children }: { children: ReactNode }) => (
    <MemoryRouter initialEntries={[initialUrl]}>{children}</MemoryRouter>
  );
}

function render(url = "/artists") {
  return renderHook(() => useArtistFilters(), {
    wrapper: wrapper(url),
  });
}

describe("useArtistFilters — parsing", () => {
  it("coerces every param into the typed filter set", () => {
    const { result } = render(
      "/artists?q=bowie&favorites=1&sort=track_count_desc",
    );

    expect(result.current.filters).toEqual({
      search: "bowie",
      scope: "favorites",
      sort: { field: "track_count", dir: "desc" },
    });
  });

  it("accepts either truthy spelling of the favorites param", () => {
    // The Dashboard links with `?favorites=1`; a hand-edited URL may say `true`.
    expect(render("/artists?favorites=true").result.current.filters.scope).toBe(
      "favorites",
    );
    expect(render("/artists?favorites=0").result.current.filters.scope).toBe(
      "all",
    );
  });

  it("normalizes garbage sorts instead of passing them downstream", () => {
    for (const raw of ["nonsense", "name_sideways", "favorited_at_asc"]) {
      expect(
        render(`/artists?sort=${raw}`).result.current.filters.sort,
      ).toEqual({
        field: "play_count",
        dir: "desc",
      });
    }
  });

  it("applies the search only once the input reaches two characters", () => {
    const { result } = render("/artists?q=b");
    expect(result.current.searchInput).toBe("b");
    expect(result.current.filters.search).toBeNull();

    act(() => result.current.setSearch("bo"));
    expect(result.current.filters.search).toBe("bo");
  });
});

describe("useArtistFilters — writes", () => {
  it("adds to the filters of a link that opened the page since", () => {
    const { result } = renderHook(
      () => ({ artists: useArtistFilters(), navigate: useNavigate() }),
      { wrapper: wrapper("/artists") },
    );
    act(() => result.current.navigate("/artists?q=eno"));

    act(() => result.current.artists.setScope("favorites"));

    expect(result.current.artists.searchParams.toString()).toBe(
      "q=eno&favorites=1",
    );
  });

  it("projects the filter set onto GET /artists params", () => {
    const { result } = render("/artists?q=eno&favorites=1&sort=name_desc");

    expect(result.current.toQueryParams()).toEqual({
      search: "eno",
      favorites_only: true,
      sort: "name_desc",
    });
  });

  it("sorts shared names together, whatever the sort was", () => {
    const { result } = render("/artists?favorites=1&sort=track_count_desc");

    act(() => result.current.setScope("same_name"));

    expect(result.current.toQueryParams()).toEqual({
      search: undefined,
      favorites_only: undefined,
      same_name: true,
      sort: "name_asc",
    });
  });

  it("leaves the sort of shared names behind with the scope", () => {
    const { result } = render("/artists?same_name=1&sort=name_asc");

    act(() => result.current.setScope("favorites"));

    expect(result.current.searchParams.toString()).toBe("favorites=1");
  });

  it("keeps the sort between all artists and the favorites", () => {
    const { result } = render("/artists?sort=track_count_desc");

    act(() => result.current.setScope("favorites"));

    expect(result.current.filters.sort).toEqual({
      field: "track_count",
      dir: "desc",
    });
  });

  it("asks a bare URL for every artist, most plays first", () => {
    const { result } = render("/artists");

    expect(result.current.toQueryParams()).toEqual({
      search: undefined,
      favorites_only: undefined,
      sort: "play_count_desc",
    });
    expect(result.current.searchParams.toString()).toBe("");
  });

  it("drops the param rather than writing a falsy value", () => {
    const { result } = render("/artists?favorites=1&page=3");

    act(() => result.current.setScope("all"));

    expect(result.current.searchParams.get("favorites")).toBeNull();
    // Every filter write resets paging — page 3 of the old result set is gone.
    expect(result.current.searchParams.get("page")).toBeNull();
  });
});
