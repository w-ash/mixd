import { useCallback } from "react";
import { type Location, useLocation, useSearchParams } from "react-router";

/** The params last written from each location that the router still shows. */
const written = new WeakMap<Location, URLSearchParams>();

/**
 * The search params, and one way to write them.
 *
 * The router shows a new location in a transition, so a second write can come
 * before the first one shows: a search box that loses the focus to a filter does
 * this. Each write therefore builds on the last, whichever hook made it.
 *
 * A write keeps the link state, because a filter or a page change must not break
 * the way back (see `BackLink`).
 */
export function useUrlParams() {
  const [searchParams, setSearchParams] = useSearchParams();
  const location = useLocation();

  const updateParams = useCallback(
    (
      update: (params: URLSearchParams) => void,
      { replace }: { replace: boolean },
    ) => {
      const next = new URLSearchParams(written.get(location) ?? searchParams);
      update(next);
      written.set(location, next);
      setSearchParams(next, { replace, state: location.state });
    },
    [searchParams, setSearchParams, location],
  );

  return { searchParams, updateParams };
}
