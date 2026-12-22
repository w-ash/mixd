/**
 * URL-backed pagination.
 *
 * `?page=` is the single source of truth, so a paged view is shareable and
 * survives a reload. {@link usePagination} covers plain offset paging;
 * {@link useKeysetPagination} adds the cursor bookkeeping a keyset endpoint
 * needs, so a list page does not reimplement it.
 */

import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { useLocation } from "react-router";

import type { TablePaginationProps } from "#/components/shared/TablePagination";
import { useUrlParams } from "#/hooks/useUrlParams";

const PAGE_PARAM = "page";

interface UsePaginationOptions {
  defaultLimit?: number;
}

/** What the page controls show, once the total is known. */
interface PageControls {
  /** 1-indexed current page, clamped to [1, totalPages] */
  page: number;
  /** Total pages derived from total + limit, minimum 1 */
  totalPages: number;
}

interface PageRequest {
  /** Items per page */
  limit: number;
  /**
   * API offset, derived from the raw URL page and deliberately NOT clamped
   * against `totalPages`: a deep link has to fire the right query on a cold
   * load, before any total is known.
   */
  offset: number;
  /** Navigate to a page — updates ?page= in URL, removes param for page 1 */
  setPage: (page: number) => void;
}

interface UsePaginationResult extends PageRequest {
  /**
   * The `TablePagination` props for a total. The total arrives with the
   * response, and the query that reports it needs this hook's `offset` to fire.
   */
  controlsFor: (total: number) => TablePaginationProps;
}

/** The slice of a list response this module reads. */
interface KeysetResponse {
  data?: readonly unknown[];
  total?: number | null;
  next_cursor?: string | null;
}

interface UseKeysetPaginationResult extends PageRequest {
  /** The size of the whole result set, once a response has given it. */
  total: number | undefined;
  /** The `TablePagination` props. */
  controls: TablePaginationProps;
  /** Cursor for the requested page, once a previous response has supplied one. */
  cursor: string | undefined;
  /**
   * Record the answer to the current request, and never the rows of the request
   * before it that stay on screen. Its `total` drives the controls; its
   * `next_cursor` becomes the cursor for the page after the current one.
   * Call it during render, right after the query.
   */
  rememberNextCursor: (response: KeysetResponse | undefined) => void;
}

/** Page 1 is the URL with no page in it. */
const setPageParam = (page: number) => (params: URLSearchParams) => {
  if (page <= 1) params.delete(PAGE_PARAM);
  else params.set(PAGE_PARAM, String(page));
};

/** The page that the URL names, coerced to a whole page at or above 1. */
function usePageParam(limit: number) {
  const { searchParams, updateParams } = useUrlParams();

  const raw = Number(searchParams.get(PAGE_PARAM) ?? "1");
  const rawPage = Number.isFinite(raw) && raw >= 1 ? raw : 1;

  const setPage = useCallback(
    (nextPage: number) =>
      updateParams(setPageParam(nextPage), { replace: false }),
    [updateParams],
  );

  return {
    rawPage,
    limit,
    offset: (rawPage - 1) * limit,
    setPage,
    updateParams,
  };
}

/** Names the list that the URL describes: everything in it except the page. */
function useResultSet(): string {
  const { pathname, search } = useLocation();
  const params = new URLSearchParams(search);
  params.delete(PAGE_PARAM);
  return `${pathname}?${params}`;
}

function derivePages(
  rawPage: number,
  total: number,
  limit: number,
): PageControls {
  const totalPages = total > 0 ? Math.ceil(total / limit) : 1;
  return {
    // Display page is clamped so UI controls are always valid.
    page: Math.max(1, Math.min(rawPage, totalPages)),
    totalPages,
  };
}

export function usePagination({
  defaultLimit = 50,
}: UsePaginationOptions = {}): UsePaginationResult {
  const { rawPage, limit, offset, setPage } = usePageParam(defaultLimit);
  return {
    limit,
    offset,
    setPage,
    controlsFor: (total) => ({
      ...derivePages(rawPage, total, limit),
      total,
      limit,
      onPageChange: setPage,
    }),
  };
}

/**
 * Pagination for a keyset endpoint.
 *
 * Sequential navigation follows the cursor each response hands back rather than
 * a deepening offset scan; a page nobody has stepped through yet — a deep link,
 * a jump — falls back to the offset. The cursors and the total describe one
 * result set, so they go when anything in the URL except the page changes.
 *
 * `total` arrives through `rememberNextCursor` rather than as an argument: the
 * query that reports it needs this hook's `offset` and `cursor` to fire at all.
 */
export function useKeysetPagination({
  defaultLimit = 50,
}: UsePaginationOptions = {}): UseKeysetPaginationResult {
  const { rawPage, limit, offset, setPage } = usePageParam(defaultLimit);
  const resultSet = useResultSet();
  const [total, setTotal] = useState<number>();
  // Page number → cursor for the page AFTER it.
  const cursorsRef = useRef<Map<number, string>>(new Map());
  const recordedRef = useRef<KeysetResponse>(undefined);

  // Reset during render, so that no request pairs the new filters with an old
  // cursor, however the filters changed: a write, a link, or Back.
  const [knownSet, setKnownSet] = useState(resultSet);
  if (knownSet !== resultSet) {
    setKnownSet(resultSet);
    setTotal(undefined);
    cursorsRef.current.clear();
  }

  const rememberNextCursor = useCallback(
    (response: KeysetResponse | undefined) => {
      // The same response again is a repeated render, or the rows that stay on
      // screen until the next page or result set arrives. Its cursor is not one
      // for this page.
      if (response !== recordedRef.current) {
        recordedRef.current = response;
        const next = response?.next_cursor;
        if (next) cursorsRef.current.set(rawPage, next);
        // Past the end. A page asked for by offset reports the new total.
        if (response?.data?.length === 0) cursorsRef.current.clear();
      }
      // The backend only sends `total` on the first page of a result set
      // (`include_total=not has_cursor`) — a cursor page reports `total: null`.
      // Keep the last known total rather than collapsing it to 0, or
      // `totalPages` would drop to 1 and the pagination controls would unmount
      // out from under a user who just paged forward.
      // Setting state during render: React re-runs this component with the new
      // total before committing, so the controls below never render a stale
      // page count.
      const nextTotal = response?.total;
      if (nextTotal != null && nextTotal !== total) setTotal(nextTotal);
    },
    [rawPage, total],
  );

  return {
    limit,
    offset,
    setPage,
    total,
    controls: {
      ...derivePages(rawPage, total ?? 0, limit),
      total: total ?? 0,
      limit,
      onPageChange: setPage,
    },
    cursor: cursorsRef.current.get(rawPage - 1),
    rememberNextCursor,
  };
}

interface ListQuery {
  data: { data: unknown } | undefined;
  isFetching: boolean;
}

/**
 * Goes to the last page when the URL names one after it: an old link, or a list
 * that got shorter. A response with no total only says that this page is empty,
 * so it goes back by one.
 *
 * Call it with the page's list query. True while it is on its way, when the page
 * must show its loading state and not "nothing here".
 */
export function usePageInRange(
  { data, isFetching }: ListQuery,
  limit: number,
): boolean {
  const { updateParams, rawPage } = usePageParam(limit);

  const list = data?.data as KeysetResponse | undefined;
  // An empty page from the cache can have rows again by now.
  const isEmpty = !isFetching && list?.data?.length === 0;
  const lastPage =
    list?.total == null
      ? rawPage - 1
      : derivePages(rawPage, list.total, limit).totalPages;
  const isPastEnd = isEmpty && lastPage >= 1 && lastPage < rawPage;

  useLayoutEffect(() => {
    // Back must not return to the page that is not there.
    if (isPastEnd) updateParams(setPageParam(lastPage), { replace: true });
  }, [isPastEnd, lastPage, updateParams]);

  return isPastEnd;
}
