/**
 * The page to open after sign-in, from a `redirectTo` parameter.
 *
 * Anyone can write that parameter into a link, so only a path in this app
 * counts. A sign-in page is not a destination. Anything else gives the home page.
 */
export function returnPath(redirectTo: string | null): string {
  const { origin } = window.location;
  if (!redirectTo || !URL.canParse(redirectTo, origin)) return "/";
  const url = new URL(redirectTo, origin);
  if (
    url.origin !== origin ||
    url.pathname.startsWith("//") ||
    url.pathname.startsWith("/auth/")
  ) {
    return "/";
  }
  return url.pathname + url.search + url.hash;
}

/** The address of a sign-in view that keeps the page to open afterwards. */
export function authPath(view: string, redirectTo: string | null): string {
  const path = `/auth/${view}`;
  return redirectTo ? `${path}?${new URLSearchParams({ redirectTo })}` : path;
}

/**
 * An address on the sign-in page for a user who comes back to it, from the
 * sign-in service or by a page load. With a session, the page opens the one that
 * the user came for. Without, `after` tells it what to say:
 *
 * - `signedIn`: a sign-in that worked, so the browser dropped the session.
 * - `apple`: a sign-in that failed at Apple.
 * - `confirmed`: a confirmed address, but no sign-in after it.
 */
export function landingUrl(
  after: "signedIn" | "apple" | "confirmed",
  redirectTo: string | null,
): string {
  const url = new URL("/auth/sign-in", window.location.origin);
  url.searchParams.set(after, "1");
  url.searchParams.set("redirectTo", returnPath(redirectTo));
  return url.href;
}
