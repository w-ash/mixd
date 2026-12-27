import { ApiError } from "#/api/client";

/**
 * What to tell the user, for each error code of the sign-in service, and for
 * those that mixd adds when it changes an address.
 */
const MESSAGES: Record<string, string> = {
  INVALID_EMAIL_OR_PASSWORD:
    "That email and password don't match an account. Check both, or reset your password.",
  INVALID_PASSWORD:
    "That isn't this account's password. Check it, then try again.",
  SESSION_EXPIRED:
    "You signed in too long ago for this. Sign out, sign in again, then try once more.",
  CREDENTIAL_ACCOUNT_NOT_FOUND:
    "This account has no password. Load the page again, then try once more.",
  INVALID_EMAIL: "That isn't an email address.",
  USER_ALREADY_EXISTS_USE_ANOTHER_EMAIL:
    "That address already has an account. Sign in, or reset the password.",
  PASSWORD_TOO_SHORT: "That password is too short. Use at least 8 characters.",
  PASSWORD_TOO_LONG: "That password is too long. Use at most 128 characters.",
  INVALID_OTP:
    "That isn't the code from our last email. Check it, or send a new one.",
  OTP_EXPIRED: "That code has expired. Send a new one.",
  TOO_MANY_ATTEMPTS:
    "That was too many wrong codes, so this one no longer works. Send a new one.",
  EMAIL_NOT_VERIFIED:
    "The sign-in service still counts your address as not confirmed. Sign out, sign in again, then try once more.",
  ADDRESS_UNCHANGED: "That is this account's address already.",
  ADDRESS_NOT_ALLOWED:
    "This mixd isn't open to that address, so the change would lock you out. Ask the person who runs this mixd to let the address in, then try again.",
  ADDRESS_TAKEN:
    "That address already has a mixd account. Use another one, or ask the person who runs this mixd to delete that account.",
  ADDRESS_CHANGED:
    "This account's address was changed somewhere else in the meantime. Load the page again.",
  INVALID_CURRENT_OTP:
    "The code from your current address isn't right. Check it, or send new ones.",
};

/**
 * What to tell the user, for each error code on the way back from Apple. The
 * codes are Better Auth's; Apple's own is `user_cancelled_authorize`.
 */
const APPLE_MESSAGES: Record<string, string> = {
  account_not_linked:
    "Your address already has a mixd account, and Apple isn't linked to it yet. Sign in with your password, then choose Link Apple under Settings → Account.",
  email_does_not_match:
    "Apple passed on another address than this account's, so nothing was linked. In your Apple Account settings, open Sign in with Apple and delete mixd. Then link Apple again and share this account's address.",
  account_already_linked_to_different_user:
    "That Apple Account already opens another mixd account. If that one is empty, ask the person who runs this mixd to delete it, then link Apple again.",
  email_not_found:
    "Apple passed on no address, and mixd needs one. In your Apple Account settings, open Sign in with Apple and delete mixd. Then try again.",
};
const CANCELLED = ["user_cancelled_authorize", "access_denied"];

/** What went wrong at Apple, from the `error` on the page's address. */
export function appleErrorMessage(code: string | null): string | null {
  if (code === null || CANCELLED.includes(code)) return null;
  if (Object.hasOwn(APPLE_MESSAGES, code)) return APPLE_MESSAGES[code];
  // Anyone can write an address, so only what looks like a code is shown.
  const shown = /^\w{1,64}$/.test(code) ? ` (${code})` : "";
  return `Something went wrong between Apple and mixd. Try again, or use your password.${shown}`;
}

/** What the sign-in service answered to a failed call, if it did answer. */
export function authAnswer(
  error: unknown,
): { code?: string; status?: number } | undefined {
  // mixd's API gives the service's codes on, in its own kind of error.
  if (error instanceof ApiError) return error;
  return (error as { error?: { code?: string; status?: number } } | null)
    ?.error;
}

const logged = new WeakSet<object>();

/** Logs an answer that mixd has no words for. It names nobody and no secret. */
function logOnce(answer: { code?: string; status?: number }) {
  if (logged.has(answer)) return;
  logged.add(answer);
  const { code, status } = answer;
  console.error("Unknown answer from the sign-in service", { code, status });
}

/**
 * One sentence on a failed call to the sign-in service, with what to do. It runs
 * on each render, so it logs an unknown answer only the first time.
 */
export function authErrorMessage(error: unknown): string {
  const answer = authAnswer(error);
  if (!answer) {
    return "mixd can't reach its sign-in service. Check your connection and try again.";
  }
  if (answer.code && Object.hasOwn(MESSAGES, answer.code)) {
    return MESSAGES[answer.code];
  }
  if (answer.status === 429) {
    return "That was too many tries. Wait a minute, then try again.";
  }
  logOnce(answer);
  const shown = [answer.code, answer.status].filter(Boolean).join(", ");
  return `The sign-in service had a problem. Try again in a moment. (${shown})`;
}
