import { useDeferredValue, useState } from "react";

/** Shortest input that reaches the API — below this the search is not applied. */
export const MIN_SEARCH_LENGTH = 2;

interface UseTrackSearchResult {
  /** Current input value — updates on every keystroke */
  search: string;
  /** Set the search input value */
  setSearch: (value: string) => void;
  /** Deferred value — lags behind `search` while React renders */
  deferredSearch: string;
  /** True when the deferred value hasn't caught up to the input yet */
  isSearching: boolean;
}

/**
 * Search text for a picker. The input shows each keystroke at once, and
 * `deferredSearch`, which the query uses, follows when React has the time.
 */
export function useTrackSearch(): UseTrackSearchResult {
  const [search, setSearch] = useState("");
  const deferredSearch = useDeferredValue(search);
  const isSearching = search !== deferredSearch;

  return { search, setSearch, deferredSearch, isSearching };
}
