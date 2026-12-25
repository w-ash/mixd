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
 * The address where a finished sign-in lands: the sign-in page, which reads the
 * new session and opens the page the user came for.
 *
 * `signedIn` lets it tell a browser that dropped the session from a new visitor.
 */
export function signedInUrl(redirectTo: string | null): string {
  const url = new URL("/auth/sign-in", window.location.origin);
  url.searchParams.set("signedIn", "1");
  url.searchParams.set("redirectTo", returnPath(redirectTo));
  return url.href;
}
