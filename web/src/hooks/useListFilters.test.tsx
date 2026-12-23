import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, useLocation, useNavigate } from "react-router";
import { describe, expect, it } from "vitest";

import type { SortState } from "./sort-param";
import { useListFilters } from "./useListFilters";

const LABELS = { name: "Name", size: "Size" };
const DEFAULT_SORT: SortState<keyof typeof LABELS> = {
  field: "name",
  dir: "asc",
};

function render(url: string) {
  return renderHook(
    () => ({
      list: useListFilters({ sortLabels: LABELS, defaultSort: DEFAULT_SORT }),
      navigate: useNavigate(),
      location: useLocation(),
    }),
    {
      wrapper: ({ children }: { children: ReactNode }) => (
        <MemoryRouter initialEntries={[url]}>{children}</MemoryRouter>
      ),
    },
  );
}

describe("useListFilters", () => {
  it("drops the search when a link opens the list without one", () => {
    const { result } = render("/list?q=night");

    act(() => result.current.navigate("/list"));

    expect(result.current.list.searchInput).toBe("");
    expect(result.current.list.search).toBeNull();
  });

  it("brings back the search of the page that Back returns to", () => {
    const { result } = render("/list?q=night");
    act(() => result.current.navigate("/list?q=day"));

    act(() => result.current.navigate(-1));

    expect(result.current.list.searchInput).toBe("night");
    expect(result.current.list.search).toBe("night");
  });

  it("searches within the filters of a link that opened the list since", () => {
    const { result } = render("/list");
    act(() => result.current.navigate("/list?sort=size_desc"));

    act(() => result.current.list.setSearch("night"));

    expect(result.current.location.search).toBe("?sort=size_desc&q=night");
  });

  it("writes the sort that a header asks for", () => {
    const { result } = render("/list?q=night&page=3");

    act(() => result.current.list.tableSort.onSort("size", "desc"));

    expect(result.current.location.search).toBe("?q=night&sort=size_desc");
    expect(result.current.list.sort).toEqual({ field: "size", dir: "desc" });
  });
});
