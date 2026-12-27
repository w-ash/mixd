import { describe, expect, it, vi } from "vitest";

import { ApiError } from "#/api/client";
import { appleErrorMessage, authErrorMessage } from "./auth-errors";

describe("appleErrorMessage", () => {
  it.each([null, "user_cancelled_authorize", "access_denied"])(
    "says nothing for %s, because nothing went wrong",
    (code) => {
      expect(appleErrorMessage(code)).toBeNull();
    },
  );
});

describe("appleErrorMessage for an unknown code", () => {
  it.each([
    ["unable_to_link_account", "use your password. (unable_to_link_account)"],
    ["Call 555 now", "use your password."],
  ])("ends %s well", (code, end) => {
    expect(appleErrorMessage(code)?.endsWith(end)).toBe(true);
  });
});

describe("authErrorMessage", () => {
  // The lengths are the limits of the sign-in service.
  it.each([
    ["INVALID_EMAIL", "email address"],
    ["USER_ALREADY_EXISTS_USE_ANOTHER_EMAIL", "already has an account"],
    ["PASSWORD_TOO_SHORT", "at least 8 characters"],
    ["PASSWORD_TOO_LONG", "at most 128 characters"],
    ["INVALID_OTP", "isn't the code"],
    ["OTP_EXPIRED", "has expired"],
    ["TOO_MANY_ATTEMPTS", "too many wrong codes"],
    ["ADDRESS_UNCHANGED", "address already"],
    [
      "ADDRESS_NOT_ALLOWED",
      "Ask the person who runs this mixd to let the address in",
    ],
    ["ADDRESS_TAKEN", "already has a mixd account"],
    ["ADDRESS_CHANGED", "Load the page again"],
    ["INVALID_CURRENT_OTP", "from your current address isn't right"],
  ])("says for %s what to change", (code, said) => {
    expect(authErrorMessage({ error: { code, status: 400 } })).toContain(said);
    // mixd's API gives the same codes on.
    expect(authErrorMessage(new ApiError(422, code, ""))).toContain(said);
  });

  it("logs an unknown answer once, with nothing about the user", () => {
    const log = vi.spyOn(console, "error").mockImplementation(() => {});
    const error = {
      error: { code: "ODD", status: 418, message: "for ada@example.com" },
    };
    authErrorMessage(error);
    expect(authErrorMessage(error)).toBe(
      "The sign-in service had a problem. Try again in a moment. (ODD, 418)",
    );
    authErrorMessage({ error: { code: "INVALID_OTP", status: 400 } });

    expect(log.mock.calls).toEqual([
      ["Unknown answer from the sign-in service", { code: "ODD", status: 418 }],
    ]);
    log.mockRestore();
  });
});
