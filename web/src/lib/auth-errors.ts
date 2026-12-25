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
