/** What to tell the user, for each error code of the sign-in service. */
const MESSAGES: Record<string, string> = {
  INVALID_EMAIL_OR_PASSWORD:
    "That email and password don't match an account. Check both, or reset your password.",
  INVALID_EMAIL: "That isn't an email address.",
  EMAIL_NOT_VERIFIED:
    "Confirm your address first: open the link in the email we sent you.",
  USER_ALREADY_EXISTS_USE_ANOTHER_EMAIL:
    "That address already has an account. Sign in, or reset the password.",
  PASSWORD_TOO_SHORT: "That password is too short. Use at least 8 characters.",
  PASSWORD_TOO_LONG: "That password is too long. Use at most 128 characters.",
  INVALID_TOKEN: "This link no longer works. Ask for a new one.",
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
  return Object.hasOwn(APPLE_MESSAGES, code)
    ? APPLE_MESSAGES[code]
    : "Something went wrong between Apple and mixd. Try again, or use your password.";
}

/** One sentence on a failed call to the sign-in service, with what to do. */
export function authErrorMessage(error: unknown): string {
  const answer = (
    error as { error?: { code?: string; status?: number } } | null
  )?.error;
  if (!answer) {
    return "mixd can't reach its sign-in service. Check your connection and try again.";
  }
  if (answer.code && Object.hasOwn(MESSAGES, answer.code)) {
    return MESSAGES[answer.code];
  }
  if (answer.status === 429) {
    return "That was too many tries. Wait a minute, then try again.";
  }
  return "The sign-in service had a problem. Try again in a moment.";
}
