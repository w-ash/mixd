import { describe, expect, it } from "vitest";

import { authPath, landingUrl, returnPath } from "./return-path";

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

describe("authPath", () => {
  it("carries the page to open afterwards, with its query", () => {
    expect(authPath("sign-up", "/library?q=eno&sort=title")).toBe(
      "/auth/sign-up?redirectTo=%2Flibrary%3Fq%3Deno%26sort%3Dtitle",
    );
  });

  it("is the bare view without one", () => {
    expect(authPath("sign-in", null)).toBe("/auth/sign-in");
  });
});

describe("landingUrl", () => {
  it("lands on the sign-in page of this app, on the way to the page asked for", () => {
    expect(landingUrl("signedIn", "/library?q=eno")).toBe(
      "http://localhost:3000/auth/sign-in?signedIn=1&redirectTo=%2Flibrary%3Fq%3Deno",
    );
  });

  it("takes no address outside this app", () => {
    expect(landingUrl("signedIn", "https://evil.example/")).toBe(
      "http://localhost:3000/auth/sign-in?signedIn=1&redirectTo=%2F",
    );
  });
});
