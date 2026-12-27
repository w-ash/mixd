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
import { BetterAuthReactAdapter } from "@neon/auth/react/adapters";

const NEON_AUTH_URL = import.meta.env.VITE_NEON_AUTH_URL as string | undefined;

// `createAuthClient` returns this same client, but its type leaves out `emailOtp`.
export const authClient = NEON_AUTH_URL
  ? BetterAuthReactAdapter()(NEON_AUTH_URL).getBetterAuthInstance()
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

/**
 * Emails a code to an address that a user wants for their account. The service
 * has no code for that, so it is the one for signing in. It makes no account.
 */
export async function sendNewAddressCode(email: string) {
  await authService().emailOtp.sendVerificationOtp({ email, type: "sign-in" });
}

/** Emails the user a code that confirms their address. */
export async function sendConfirmationCode(email: string) {
  await authService().emailOtp.sendVerificationOtp({
    email,
    type: "email-verification",
  });
}

/** Ends the user's sessions on other devices. Says whether it worked. */
export async function signOutOtherDevices(): Promise<boolean> {
  try {
    const { data } = await authService().revokeOtherSessions();
    return data?.status === true;
  } catch {
    return false;
  }
}

/**
 * Reads the session anew, after a change to its user, and gives the user who is
 * signed in now.
 *
 * The client answers from its own copy until the token ends, and only this
 * header takes it past that copy.
 */
export async function refreshSession(signal?: AbortSignal) {
  const client = authService();
  const { data } = await client.getSession({
    query: { disableCookieCache: true },
    fetchOptions: { headers: { "X-Force-Fetch": "true" }, signal },
  });
  await client.$store.atoms.session.get().refetch();
  return data?.user;
}
