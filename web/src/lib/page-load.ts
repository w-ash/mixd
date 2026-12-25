/**
 * Opens an address with a page load, which clears all that this page holds:
 * queries, stores, open streams.
 *
 * Back can bring this page out of the browser's memory with all of it, so the
 * page then loads again.
 */
export function loadPage(address: string) {
  window.addEventListener("pageshow", () => window.location.reload());
  window.location.replace(address);
}
