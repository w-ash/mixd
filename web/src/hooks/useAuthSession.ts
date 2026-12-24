import { useAuthenticate } from "@neondatabase/auth/react/ui";

/**
 * The signed-in user's session, from the auth library.
 *
 * The library's own redirect to the sign-in page is off: it reads the URL after
 * `AuthGuard` changed it, and it would also leave the sign-up and password pages.
 * `AuthGuard` is the one place that sends a signed-out user to sign in.
 */
export function useAuthSession() {
  return useAuthenticate({ enabled: false });
}
