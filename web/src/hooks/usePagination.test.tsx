import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, useLocation } from "react-router";
import { describe, expect, it } from "vitest";

import { useKeysetPagination, usePagination } from "./usePagination";

function wrapper(initialPath = "/") {
  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <MemoryRouter initialEntries={[initialPath]}>{children}</MemoryRouter>
    );
  };
}

describe("usePagination", () => {
  it("returns page 1 with offset 0 when no URL param", () => {
    const { result } = renderHook(() => usePagination(100), {
      wrapper: wrapper(),
    });

    expect(result.current.page).toBe(1);
    expect(result.current.offset).toBe(0);
    expect(result.current.limit).toBe(50);
    expect(result.current.totalPages).toBe(2);
  });

  it("reads explicit page from URL", () => {
    const { result } = renderHook(() => usePagination(150), {
      wrapper: wrapper("/?page=2"),
    });

    expect(result.current.page).toBe(2);
    expect(result.current.offset).toBe(50);
    expect(result.current.totalPages).toBe(3);
  });

  it("clamps display page when URL page exceeds totalPages", () => {
    const { result } = renderHook(() => usePagination(100), {
      wrapper: wrapper("/?page=99"),
    });

    // Display page clamped to totalPages
    expect(result.current.page).toBe(2);
    // Offset uses raw page (for deep-link correctness before total is known)
    expect(result.current.offset).toBe((99 - 1) * 50);
  });

  it("clamps negative page to 1", () => {
    const { result } = renderHook(() => usePagination(100), {
      wrapper: wrapper("/?page=-5"),
    });

    expect(result.current.page).toBe(1);
    expect(result.current.offset).toBe(0);
  });

  it("treats NaN page as 1", () => {
    const { result } = renderHook(() => usePagination(100), {
      wrapper: wrapper("/?page=abc"),
    });

    expect(result.current.page).toBe(1);
    expect(result.current.offset).toBe(0);
  });

  it("returns totalPages=1 when total is 0", () => {
    const { result } = renderHook(() => usePagination(0), {
      wrapper: wrapper(),
    });

    expect(result.current.totalPages).toBe(1);
    expect(result.current.page).toBe(1);
  });

  it("respects custom defaultLimit", () => {
    const { result } = renderHook(
      () => usePagination(100, { defaultLimit: 25 }),
      { wrapper: wrapper("/?page=3") },
    );

    expect(result.current.limit).toBe(25);
    expect(result.current.totalPages).toBe(4);
    expect(result.current.offset).toBe(50); // (3 - 1) * 25
  });

  it("setPage updates URL param for page > 1", () => {
    const { result } = renderHook(() => usePagination(200), {
      wrapper: wrapper(),
    });

    act(() => {
      result.current.setPage(3);
    });

    expect(result.current.page).toBe(3);
    expect(result.current.offset).toBe(100);
  });

  it("setPage removes param when navigating to page 1", () => {
    const { result } = renderHook(
      () => ({ pagination: usePagination(200), location: useLocation() }),
      { wrapper: wrapper("/?page=3&sort=title") },
    );

    act(() => {
      result.current.pagination.setPage(1);
    });

    expect(result.current.pagination.page).toBe(1);
    expect(result.current.pagination.offset).toBe(0);
    // Page 1 is the canonical URL: no `?page=1`, other params untouched.
    expect(result.current.location.search).toBe("?sort=title");
  });

  it("setPage keeps the link state, so a back link still works on page 2", () => {
    const from = { from: "/artists?favorites=1" };
    const { result } = renderHook(
      () => ({ pagination: usePagination(200), location: useLocation() }),
      {
        wrapper: ({ children }) => (
          <MemoryRouter
            initialEntries={[{ pathname: "/artists/1", state: from }]}
          >
            {children}
          </MemoryRouter>
        ),
      },
    );

    act(() => result.current.pagination.setPage(2));

    expect(result.current.location.search).toBe("?page=2");
    expect(result.current.location.state).toEqual(from);
  });
});

describe("useKeysetPagination", () => {
  it("derives the controls from the recorded response total", () => {
    const { result } = renderHook(
      () => useKeysetPagination({ defaultLimit: 25 }),
      { wrapper: wrapper("/?page=2") },
    );

    act(() => result.current.rememberNextCursor({ total: 100 }));

    expect(result.current.page).toBe(2);
    expect(result.current.offset).toBe(25);
    expect(result.current.totalPages).toBe(4);
  });

  it("hands the next page the cursor the previous one reported", () => {
    const { result, rerender } = renderHook(
      () => useKeysetPagination({ defaultLimit: 25 }),
      { wrapper: wrapper() },
    );

    // Page 1 has no cursor to follow — it is the start of the result set.
    expect(result.current.cursor).toBeUndefined();

    act(() =>
      result.current.rememberNextCursor({ total: 100, next_cursor: "c1" }),
    );
    act(() => result.current.setPage(2));
    rerender();

    expect(result.current.cursor).toBe("c1");
    // The offset still describes the same page, for a cold deep link.
    expect(result.current.offset).toBe(25);
  });

  it("drops cached cursors on reset — they describe a stale result set", () => {
    const { result, rerender } = renderHook(
      () => useKeysetPagination({ defaultLimit: 25 }),
      { wrapper: wrapper() },
    );

    act(() =>
      result.current.rememberNextCursor({ total: 100, next_cursor: "c1" }),
    );
    act(() => result.current.resetCursors());
    act(() => result.current.setPage(2));
    rerender();

    expect(result.current.cursor).toBeUndefined();
  });

  it("treats a missing response as no results", () => {
    const { result } = renderHook(() => useKeysetPagination(), {
      wrapper: wrapper(),
    });

    act(() => result.current.rememberNextCursor(undefined));

    expect(result.current.totalPages).toBe(1);
    expect(result.current.page).toBe(1);
  });

  // Regression: the backend only sends `total` on the first page of a result
  // set (`include_total=not has_cursor`) — a cursor page reports `total:
  // null`. That used to collapse totalPages to 1 and unmount the pagination
  // controls on every page beyond the first.
  it("keeps the last known total when a cursor page reports total: null", () => {
    const { result } = renderHook(
      () => useKeysetPagination({ defaultLimit: 50 }),
      { wrapper: wrapper() },
    );

    act(() =>
      result.current.rememberNextCursor({ total: 120, next_cursor: "c1" }),
    );
    expect(result.current.totalPages).toBe(3);

    act(() => result.current.setPage(2));
    act(() => result.current.rememberNextCursor({ total: null }));

    expect(result.current.totalPages).toBe(3);
  });

  it("resetCursors clears the remembered total along with the cursors", () => {
    const { result } = renderHook(
      () => useKeysetPagination({ defaultLimit: 50 }),
      { wrapper: wrapper() },
    );

    act(() =>
      result.current.rememberNextCursor({ total: 120, next_cursor: "c1" }),
    );
    expect(result.current.totalPages).toBe(3);

    act(() => result.current.resetCursors());

    expect(result.current.totalPages).toBe(1);
  });
});
