import { describe, expect, it } from "vitest";

import { returnPath } from "./return-path";

describe("returnPath", () => {
  it("keeps a page of this app with its query", () => {
    expect(returnPath("/oauth/consent?client_id=a&state=b")).toBe(
      "/oauth/consent?client_id=a&state=b",
    );
  });

  it.each([
    null,
    "",
    "/auth/sign-in",
    "/auth/sign-in?redirectTo=%2Flibrary",
    "https://evil.example/library",
    "//evil.example",
    "/.//evil.example",
    "javascript:alert(1)",
    "http://[",
  ])("sends %s home", (redirectTo) => {
    expect(returnPath(redirectTo)).toBe("/");
  });
});
