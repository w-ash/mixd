import { describe, expect, it } from "vitest";

import { appleErrorMessage, authErrorMessage } from "./auth-errors";

describe("appleErrorMessage", () => {
  it.each([null, "user_cancelled_authorize", "access_denied"])(
    "says nothing for %s, because nothing went wrong",
    (code) => {
      expect(appleErrorMessage(code)).toBeNull();
    },
  );
});

describe("authErrorMessage", () => {
  // The lengths are the limits of the sign-in service.
  it.each([
    ["INVALID_EMAIL", "email address"],
    ["USER_ALREADY_EXISTS_USE_ANOTHER_EMAIL", "already has an account"],
    ["PASSWORD_TOO_SHORT", "at least 8 characters"],
    ["PASSWORD_TOO_LONG", "at most 128 characters"],
  ])("says for %s what to change", (code, said) => {
    expect(authErrorMessage({ error: { code, status: 400 } })).toContain(said);
  });
});
