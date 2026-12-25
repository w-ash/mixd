/**
 * Neon Auth client, on when VITE_NEON_AUTH_URL is set.
 *
 * Without it (local dev) `authEnabled` is false, there are no sign-in routes,
 * and nobody has to sign in.
 *
 * The session cookie is on Neon's domain, so mixd's API never gets it. The API
 * gets a JWT, which the client puts in `session.token`.
 * See: https://neon.com/docs/auth/guides/plugins/jwt
 *
 * A failed call throws, and the error's `error` is the server's answer.
 */
import { createAuthClient } from "@neon/auth";
import { BetterAuthReactAdapter } from "@neon/auth/react/adapters";

const NEON_AUTH_URL = import.meta.env.VITE_NEON_AUTH_URL as string | undefined;

export const authClient = NEON_AUTH_URL
  ? createAuthClient(NEON_AUTH_URL, { adapter: BetterAuthReactAdapter() })
  : null;

export const authEnabled = authClient !== null;

/** The client, for code that runs only in a build with sign-in. */
export function authService() {
  if (!authClient) throw new Error("This build has no sign-in service");
  return authClient;
}

/** Resolve the current Bearer token, or undefined if auth is disabled / session expired. */
export async function getAuthToken(): Promise<string | undefined> {
  if (!authClient) return undefined;
  try {
    const { data } = await authClient.getSession();
    return data?.session?.token ?? undefined;
  } catch {
    return undefined;
  }
}
