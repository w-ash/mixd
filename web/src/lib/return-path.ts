/**
 * The page to open after sign-in, from a `redirectTo` parameter.
 *
 * Anyone can write that parameter into a link, so only a path in this app
 * counts. A sign-in page is not a destination. Anything else gives the home page.
 */
export function returnPath(redirectTo: string | null): string {
  if (!redirectTo) return "/";
  const url = URL.parse(redirectTo, window.location.origin);
  if (
    url?.origin !== window.location.origin ||
    url.pathname.startsWith("//") ||
    url.pathname.startsWith("/auth/")
  ) {
    return "/";
  }
  return url.pathname + url.search + url.hash;
}
