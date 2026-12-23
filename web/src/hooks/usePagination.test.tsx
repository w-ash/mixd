import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, useLocation, useNavigate } from "react-router";
import { describe, expect, it } from "vitest";

import {
  useKeysetPagination,
  usePageInRange,
  usePagination,
} from "./usePagination";

function wrapper(initialPath = "/") {
  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <MemoryRouter initialEntries={[initialPath]}>{children}</MemoryRouter>
    );
  };
}

/** The hook as a list page uses it: the total arrives after the request. */
function usePaged(total: number, options?: { defaultLimit: number }) {
  const { controlsFor, ...request } = usePagination(options);
  return { ...request, ...controlsFor(total) };
}

describe("usePagination", () => {
  it("returns page 1 with offset 0 when no URL param", () => {
    const { result } = renderHook(() => usePaged(100), {
      wrapper: wrapper(),
    });

    expect(result.current.page).toBe(1);
    expect(result.current.offset).toBe(0);
    expect(result.current.limit).toBe(50);
    expect(result.current.totalPages).toBe(2);
  });

  it("reads explicit page from URL", () => {
    const { result } = renderHook(() => usePaged(150), {
      wrapper: wrapper("/?page=2"),
    });

    expect(result.current.page).toBe(2);
    expect(result.current.offset).toBe(50);
    expect(result.current.totalPages).toBe(3);
  });

  it("clamps display page when URL page exceeds totalPages", () => {
    const { result } = renderHook(() => usePaged(100), {
      wrapper: wrapper("/?page=99"),
    });

    // Display page clamped to totalPages
    expect(result.current.page).toBe(2);
    // Offset uses raw page (for deep-link correctness before total is known)
    expect(result.current.offset).toBe((99 - 1) * 50);
  });

  it("clamps negative page to 1", () => {
    const { result } = renderHook(() => usePaged(100), {
      wrapper: wrapper("/?page=-5"),
    });

    expect(result.current.page).toBe(1);
    expect(result.current.offset).toBe(0);
  });

  it("treats NaN page as 1", () => {
    const { result } = renderHook(() => usePaged(100), {
      wrapper: wrapper("/?page=abc"),
    });

    expect(result.current.page).toBe(1);
    expect(result.current.offset).toBe(0);
  });

  it("returns totalPages=1 when total is 0", () => {
    const { result } = renderHook(() => usePaged(0), {
      wrapper: wrapper(),
    });

    expect(result.current.totalPages).toBe(1);
    expect(result.current.page).toBe(1);
  });

  it("respects custom defaultLimit", () => {
    const { result } = renderHook(() => usePaged(100, { defaultLimit: 25 }), {
      wrapper: wrapper("/?page=3"),
    });

    expect(result.current.limit).toBe(25);
    expect(result.current.totalPages).toBe(4);
    expect(result.current.offset).toBe(50); // (3 - 1) * 25
  });

  it("setPage updates URL param for page > 1", () => {
    const { result } = renderHook(() => usePaged(200), {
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
      () => ({ pagination: usePaged(200), location: useLocation() }),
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
      () => ({ pagination: usePaged(200), location: useLocation() }),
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

describe("usePagination and the history", () => {
  const open = (path: string) =>
    renderHook(
      () => ({
        pagination: usePaged(200),
        navigate: useNavigate(),
        search: useLocation().search,
      }),
      { wrapper: wrapper(path) },
    );

  it("turns the page of a list that a link opened since", () => {
    const { result } = open("/library");
    act(() => result.current.navigate("/library?q=eno"));

    act(() => result.current.pagination.setPage(2));

    expect(result.current.search).toBe("?q=eno&page=2");
  });

  it("returns to the page before on Back", () => {
    const { result } = open("/library?q=eno");
    act(() => result.current.pagination.setPage(2));

    act(() => result.current.navigate(-1));

    expect(result.current.search).toBe("?q=eno");
  });
});

describe("useKeysetPagination", () => {
  it("derives the controls from the recorded response total", () => {
    const { result } = renderHook(
      () => useKeysetPagination({ defaultLimit: 25 }),
      { wrapper: wrapper("/?page=2") },
    );

    act(() => result.current.rememberNextCursor({ total: 100 }));

    expect(result.current.controls.page).toBe(2);
    expect(result.current.offset).toBe(25);
    expect(result.current.controls.totalPages).toBe(4);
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

  it("asks by offset for a page after one that reported no cursor", () => {
    const { result } = renderHook(
      () => useKeysetPagination({ defaultLimit: 25 }),
      { wrapper: wrapper() },
    );
    act(() =>
      result.current.rememberNextCursor({ total: 25, next_cursor: null }),
    );

    act(() => result.current.setPage(2));

    // A null cursor would go to the API as the text "null".
    expect(result.current.cursor).toBeUndefined();
    expect(result.current.offset).toBe(25);
  });

  // A sidebar link or Back changes the filters without a filter write.
  it("asks for the page by offset after any other param changes", () => {
    const { result } = renderHook(
      () => ({
        pages: useKeysetPagination({ defaultLimit: 25 }),
        navigate: useNavigate(),
      }),
      { wrapper: wrapper("/artists?q=eno&page=2") },
    );
    act(() => result.current.navigate("/artists"));
    act(() =>
      result.current.pages.rememberNextCursor({
        total: 450,
        next_cursor: "unfiltered",
      }),
    );

    act(() => result.current.navigate(-1));

    expect(result.current.pages.cursor).toBeUndefined();
    expect(result.current.pages.offset).toBe(25);
    expect(result.current.pages.controls.totalPages).toBe(1);
  });

  it("does not take the previous list's cursor while its rows still show", () => {
    const { result } = renderHook(
      () => ({
        pages: useKeysetPagination({ defaultLimit: 25 }),
        navigate: useNavigate(),
      }),
      { wrapper: wrapper("/artists") },
    );
    const unfiltered = { total: 450, next_cursor: "unfiltered" };
    act(() => result.current.pages.rememberNextCursor(unfiltered));
    act(() => result.current.navigate("/artists?q=eno"));
    act(() => result.current.pages.rememberNextCursor(unfiltered));

    act(() => result.current.pages.setPage(2));

    expect(result.current.pages.cursor).toBeUndefined();
  });

  it("treats a missing response as no results", () => {
    const { result } = renderHook(() => useKeysetPagination(), {
      wrapper: wrapper(),
    });

    act(() => result.current.rememberNextCursor(undefined));

    expect(result.current.controls.totalPages).toBe(1);
    expect(result.current.controls.page).toBe(1);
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
    expect(result.current.controls.totalPages).toBe(3);

    act(() => result.current.setPage(2));
    act(() => result.current.rememberNextCursor({ total: null }));

    expect(result.current.controls.totalPages).toBe(3);
  });
});

describe("usePageInRange", () => {
  type Query = Parameters<typeof usePageInRange>[0];
  const WAITING: Query = { data: undefined, isFetching: true };
  const answer = (body: {
    data: unknown[];
    total: number | null;
    next_cursor?: string;
  }): Query => ({ data: { data: body }, isFetching: false });

  /** A list page. `answerPage` gives it an answer for one page of the URL. */
  function openList(path: string) {
    const { result, rerender } = renderHook(
      ({ page, query }: { page: number; query: Query }) => {
        const pages = useKeysetPagination({ defaultLimit: 50 });
        const current = pages.offset === (page - 1) * 50 ? query : WAITING;
        pages.rememberNextCursor(
          current.data?.data as Parameters<typeof pages.rememberNextCursor>[0],
        );
        const isLeaving = usePageInRange(current, pages.limit);
        const { search } = useLocation();
        return { pages, isLeaving, search, navigate: useNavigate() };
      },
      {
        wrapper: wrapper(path),
        initialProps: { page: 0, query: WAITING },
      },
    );
    return {
      result,
      answerPage: (page: number, query: Query) => rerender({ page, query }),
    };
  }

  it("goes to the last page, and keeps the filters", () => {
    const { result, answerPage } = openList("/library?q=eno&page=99");
    answerPage(99, answer({ data: [], total: 101 }));
    expect(result.current.search).toBe("?q=eno&page=3");
  });

  it("goes to page 1 when nothing is left, and stays there", () => {
    const { result, answerPage } = openList("/library?q=eno&page=2");
    answerPage(2, answer({ data: [], total: 0 }));
    expect(result.current.search).toBe("?q=eno");
    answerPage(1, answer({ data: [], total: 0 }));
    expect(result.current.search).toBe("?q=eno");
  });

  it("leaves the missing page out of the history", () => {
    const { result, answerPage } = openList("/library");
    act(() => result.current.navigate("/library?page=99"));
    answerPage(99, answer({ data: [], total: 101 }));
    expect(result.current.search).toBe("?page=3");

    act(() => result.current.navigate(-1));

    expect(result.current.search).toBe("");
  });

  it("stays on an empty first page when the total is unknown", () => {
    const { result, answerPage } = openList("/library");
    answerPage(1, answer({ data: [], total: null }));
    expect(result.current.isLeaving).toBe(false);
  });

  it("waits for the answer when an empty page is only the cached one", () => {
    const { result, answerPage } = openList("/library?page=2");
    answerPage(2, { ...answer({ data: [], total: 50 }), isFetching: true });
    expect(result.current.search).toBe("?page=2");
  });

  it("goes back one page when the total is unknown, and asks for it by offset", () => {
    const { result, answerPage } = openList("/library");
    answerPage(1, answer({ data: ["row"], total: 101, next_cursor: "two" }));
    act(() => result.current.pages.setPage(2));
    answerPage(2, answer({ data: ["row"], total: null, next_cursor: "three" }));
    act(() => result.current.pages.setPage(3));
    expect(result.current.pages.cursor).toBe("three");

    answerPage(3, answer({ data: [], total: null }));

    expect(result.current.search).toBe("?page=2");
    // Without a cursor the API counts the list again.
    expect(result.current.pages.cursor).toBeUndefined();
    expect(result.current.pages.offset).toBe(50);
  });
});
