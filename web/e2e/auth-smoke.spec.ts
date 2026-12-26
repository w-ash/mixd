import { expect, type Page, type Request, test } from "@playwright/test";

import { PLAYLISTS } from "./fixtures/playlists";

/**
 * Every way through the sign-in pages, up to the page the user asked for.
 *
 * Run with: pnpm --prefix web test:e2e:auth
 *
 * These tests run against a Vite dev server with VITE_NEON_AUTH_URL set.
 * Since no real auth service or API backend is running, we intercept
 * non-asset requests and return controlled responses.
 */

test.beforeEach(async ({ context }) => {
  // Intercept all non-asset requests: they would hang without a backend.
  // Static assets (JS, CSS, fonts) are served by Vite and must pass through.
  await context.route("**/*", async (route) => {
    const url = route.request().url();

    // Pages and static assets come from Vite: pass through
    if (route.request().resourceType() === "document") return route.continue();
    if (url.includes("/@") || url.includes("/node_modules/") || url.includes("/src/")) {
      return route.continue();
    }
    if (/\.(ts|tsx|js|mjs|css|svg|png|html|woff2?)(\?|$)/.test(url)) {
      return route.continue();
    }
    if (url.includes("__vite") || url.includes("favicon")) {
      return route.continue();
    }

    // Other API calls → 503 (no backend)
    return route.fulfill({
      status: 503,
      contentType: "application/json",
      body: JSON.stringify({ error: "Service unavailable" }),
    });
  });
});

const USER = {
  id: "u1",
  email: "listener@example.com",
  name: "Listener",
  emailVerified: true,
  createdAt: "2026-01-01T00:00:00.000Z",
  updatedAt: "2026-01-01T00:00:00.000Z",
};
const NEXT_USER = { ...USER, id: "u2", email: "next@example.com", name: "Next" };
const PASSWORD = "a-password-1";
const CODE = "123456";
/** The service adds it to the address on the way back from Apple. */
const VERIFIER = "neon_auth_session_verifier";

type SessionRead = "session" | "empty" | "error";

interface ServiceOptions {
  signedIn?: boolean;
  /** What a session read gives between a sign-in and the page load after it. */
  readInMemory?: SessionRead;
  /** A browser that drops the cookie never gives the session back. */
  keepsSession?: boolean;
  /** An address that isn't confirmed can't be linked, and CODE confirms it. */
  isConfirmed?: boolean;
  /** Whether a password opens an account with an address that isn't confirmed. */
  needsConfirmed?: boolean;
  /** Whether the right code also signs in, as it does in production. */
  codeSignsIn?: boolean;
}

/** Stands in for the auth service, which is on another origin than the app. */
async function authService(
  page: Page,
  {
    signedIn = false,
    readInMemory = "session",
    keepsSession = true,
    isConfirmed = true,
    needsConfirmed = false,
    codeSignsIn = true,
  }: ServiceOptions = {},
) {
  let signedInHere = false;
  let isLinked = false;
  let user = signedIn ? USER : null;
  /** What the app posted, by path. */
  const posted: Record<string, Record<string, unknown>> = {};
  const sessionOf = (user: typeof USER) => ({
    user: { ...user, emailVerified: isConfirmed },
    session: {
      id: `session-${user.id}`,
      token: `token-${user.id}`,
      userId: user.id,
      expiresAt: new Date(Date.now() + 86_400_000).toISOString(),
    },
  });

  async function answer(request: Request): Promise<[number, unknown]> {
    const path = new URL(request.url()).pathname.replace("/auth", "");
    if (request.method() === "POST") {
      posted[path] = (request.postDataJSON() ?? {}) as Record<string, unknown>;
    }
    switch (path) {
      case "/get-session": {
        if (!user || !keepsSession) return [200, null];
        const verifier = new URL(request.url()).searchParams.get(VERIFIER);
        if (verifier === "refused") {
          return [401, { code: "LINK_SESSION_NOT_FOUND" }];
        }
        if (verifier) isLinked = true;
        const hasLanded = page.url().includes("signedIn=1");
        const gives = signedInHere && !hasLanded ? readInMemory : "session";
        if (gives === "error") return [500, null];
        return [200, gives === "session" ? sessionOf(user) : null];
      }
      case "/sign-in/email":
        if (posted[path].password !== PASSWORD) {
          return [401, { code: "INVALID_EMAIL_OR_PASSWORD", message: "Invalid" }];
        }
        if (needsConfirmed && !isConfirmed) {
          return [403, { code: "EMAIL_NOT_VERIFIED", message: "Not verified" }];
        }
        user = posted[path].email === NEXT_USER.email ? NEXT_USER : USER;
        signedInHere = true;
        return [200, { redirect: false, token: "token", user }];
      case "/sign-in/social":
        return [
          200,
          {
            url: "https://appleid.apple.com/auth/authorize?client_id=mixd",
            redirect: true,
          },
        ];
      case "/sign-up/email":
        if (needsConfirmed) return [200, { token: null, user: USER }];
        user = USER;
        return [200, { token: "token", user }];
      case "/email-otp/send-verification-otp":
        return [200, { success: true }];
      case "/email-otp/verify-email":
        if (posted[path].otp !== CODE) {
          return [400, { code: "INVALID_OTP", message: "Invalid OTP" }];
        }
        isConfirmed = true;
        if (codeSignsIn) user = USER;
        return [
          200,
          { status: true, token: codeSignsIn ? "token" : null, user: USER },
        ];
      case "/list-accounts": {
        const accounts = [{ id: "a1", providerId: "credential" }];
        if (isLinked) accounts.push({ id: "a2", providerId: "apple" });
        return [200, accounts];
      }
      case "/link-social":
        if (!isConfirmed) {
          return [403, { code: "EMAIL_NOT_VERIFIED", message: "Not verified" }];
        }
        return [
          200,
          {
            url: "https://appleid.apple.com/auth/authorize?client_id=mixd",
            redirect: true,
          },
        ];
      case "/delete-user":
        if (posted[path].password !== PASSWORD) {
          return [400, { code: "INVALID_PASSWORD", message: "Invalid" }];
        }
        user = null;
        return [200, { success: true, message: "User deleted" }];
      case "/sign-out":
        user = null;
        return [200, { success: true }];
      case "/request-password-reset":
      case "/reset-password":
        return [200, { status: true }];
      default:
        return [404, null];
    }
  }

  await page.context().route("http://localhost:9999/auth/**", async (route) => {
    const [status, body] =
      route.request().method() === "OPTIONS"
        ? [200, null]
        : await answer(route.request());
    await route.fulfill({
      status,
      contentType: "application/json",
      headers: {
        "access-control-allow-origin": "http://localhost:5175",
        "access-control-allow-credentials": "true",
        "access-control-allow-headers": "content-type,x-neon-client-info",
      },
      body: JSON.stringify(body),
    });
  });
  return posted;
}

async function signIn(page: Page, password = PASSWORD, { email } = USER) {
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
}

async function signUp(page: Page) {
  await page.getByRole("link", { name: "Create an account" }).click();
  await page.getByLabel("Name").fill(USER.name);
  await page.getByLabel("Email").fill(USER.email);
  await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
  await page.getByLabel("Confirm password").fill(PASSWORD);
  await page.getByRole("button", { name: "Create account" }).click();
}

test.describe("Signed out", () => {
  test.beforeEach(({ page }) => authService(page));

  test("a visitor is sent to sign in", async ({ page }) => {
    await page.goto("/");
    await expect(page).toHaveURL(/\/auth\/sign-in\?redirectTo=%2F$/, {
      timeout: 15000,
    });
    await expect(page.getByRole("button", { name: "Sign in", exact: true })).toBeVisible();
  });

  test("the short address opens the sign-in page", async ({ page }) => {
    await page.goto("/login");
    await expect(page).toHaveURL(/\/auth\/sign-in/, { timeout: 15000 });
  });
});

test.describe("Signing in", () => {
  // The auth library reads the session again right after a sign-in, and that
  // read can come back empty or fail. The page load that follows reads it anew.
  for (const [name, readInMemory] of [
    ["the session reads work", "session"],
    ["the read after the sign-in comes back empty", "empty"],
    ["the read after the sign-in fails", "error"],
  ] as const) {
    test(`returns to the page the user came for when ${name}`, async ({
      page,
    }) => {
      await authService(page, { readInMemory });
      await page.goto("/library?q=eno");
      await signIn(page);

      await expect(page).toHaveURL(/\/library\?q=eno$/, { timeout: 15000 });
      await expect(page.getByRole("link", { name: "Dashboard" })).toBeVisible();
    });
  }

  test("a wrong password says so, and the next try works", async ({ page }) => {
    await authService(page);
    await page.goto("/library?q=eno");

    await signIn(page, "not-my-password");
    await expect(page.getByRole("alert")).toContainText(
      "That email and password don't match an account.",
    );

    await signIn(page);
    await expect(page).toHaveURL(/\/library\?q=eno$/, { timeout: 15000 });
  });

  test("a browser that drops the session is told so", async ({ page }) => {
    await authService(page, { keepsSession: false });
    await page.goto("/library");
    await signIn(page);

    await expect(page.getByRole("alert")).toContainText(
      "this browser did not keep the sign-in",
      { timeout: 15000 },
    );
    await expect(page.getByRole("button", { name: "Sign in", exact: true })).toBeVisible();
  });
});

test.describe("With Apple", () => {
  /** mixd's server says whether it is set up for Apple. */
  const offerApple = (page: Page, isOn: boolean) =>
    page.route("**/api/v1/health", (route) =>
      route.fulfill({ json: { status: "ok", apple_sign_in: isOn } }),
    );

  const standInForApple = (page: Page) =>
    page.route("https://appleid.apple.com/**", (route) =>
      route.fulfill({ contentType: "text/html", body: "<h1>Apple</h1>" }),
    );

  test("there is no button until mixd is set up for it", async ({ page }) => {
    await authService(page);
    await offerApple(page, false);
    const asked = page.waitForResponse(/\/api\/v1\/health$/);
    await page.goto("/auth/sign-in");
    await asked;
    await expect(page.getByRole("button", { name: "Sign in" })).toHaveCount(1);
  });

  test("the way there and back opens the page the user came for", async ({
    page,
  }) => {
    const posted = await authService(page);
    await offerApple(page, true);
    await standInForApple(page);
    await page.goto("/library?q=eno");
    await page.getByRole("button", { name: "Sign in with Apple" }).click();
    await expect(page.getByRole("heading", { name: "Apple" })).toBeVisible();

    // The service signs the user in and sends the browser back.
    await authService(page, { signedIn: true });
    await page.goto(String(posted["/sign-in/social"].callbackURL));
    await expect(page).toHaveURL(/\/library\?q=eno$/, { timeout: 15000 });
  });

  test("linking confirms the address, goes there and back, and is kept", async ({
    page,
  }) => {
    const posted = await authService(page, {
      signedIn: true,
      isConfirmed: false,
    });
    await offerApple(page, true);
    await standInForApple(page);
    await page.goto("/settings/account");
    await expect(page.getByText("Address not confirmed")).toBeVisible({
      timeout: 15000,
    });

    await test.step("confirm the address", async () => {
      await page.getByRole("button", { name: "Link Apple" }).click();
      await page.getByLabel("Code").fill("000000");
      await page.getByRole("button", { name: "Confirm address" }).click();
      await expect(page.getByRole("alert")).toContainText("isn't the code");
      await page.getByLabel("Code").fill(CODE);
      await page.getByRole("button", { name: "Confirm address" }).click();
      await expect(page).toHaveURL(/^https:\/\/appleid\.apple\.com\//);
    });

    // The service stores the link only when the app reads the session with this.
    await test.step("come back linked", async () => {
      const back = new URL(String(posted["/link-social"].callbackURL));
      back.searchParams.set(VERIFIER, "v1");
      await page.goto(back.href);
      await expect(page.getByText("Apple is linked")).toBeVisible({
        timeout: 15000,
      });
      await expect(page).toHaveURL(/\/settings\/account$/);
      await expect(page.getByText("Address confirmed")).toBeVisible();
    });
  });

  test("a user who leaves the page meanwhile isn't taken to Apple", async ({
    page,
  }) => {
    await authService(page, { signedIn: true });
    await offerApple(page, true);
    await standInForApple(page);
    const answered = Promise.withResolvers<void>();
    await page.route("**/auth/link-social", async (route) => {
      await answered.promise;
      await route.fallback();
    });
    await page.goto("/settings/account");
    const asked = page.waitForRequest("**/auth/link-social");
    await page.getByRole("button", { name: "Link Apple" }).click();
    const request = await asked;
    const isOver = page.waitForEvent("requestfailed", (r) => r === request);
    await page.getByRole("link", { name: "Dashboard" }).click();
    await isOver;
    answered.resolve();
    await expect(page).toHaveURL("/");
  });

  test("a link that the service refuses leaves the user signed in", async ({
    page,
  }) => {
    await authService(page, { signedIn: true });
    await offerApple(page, true);
    await page.goto(`/settings/account?${VERIFIER}=refused`);
    await page.getByRole("button", { name: "Try again" }).click();
    await expect(page.getByRole("button", { name: "Link Apple" })).toBeVisible({
      timeout: 15000,
    });
  });

  test("cancelling there comes back without a message", async ({ page }) => {
    await authService(page);
    await offerApple(page, true);
    await page.goto("/auth/sign-in?apple=1&error=user_cancelled_authorize");
    await expect(
      page.getByRole("button", { name: "Sign in with Apple" }),
    ).toBeVisible();
    await expect(page.getByRole("alert")).toHaveCount(0);
  });
});

test("signing up opens the page the user came for", async ({ page }) => {
  await authService(page);
  await page.goto("/library?q=eno");
  await signUp(page);

  await expect(page).toHaveURL(/\/library\?q=eno$/, { timeout: 15000 });
});

for (const codeSignsIn of [true, false]) {
  test(`a new user confirms the address with a code that ${codeSignsIn ? "signs in" : "doesn't sign in"}`, async ({
    page,
  }) => {
    await authService(page, {
      isConfirmed: false,
      needsConfirmed: true,
      codeSignsIn,
    });
    await page.goto("/library?q=eno");
    await signUp(page);
    await page.getByLabel("Code").fill(CODE);
    await page.getByRole("button", { name: "Confirm address" }).click();

    await expect(page).toHaveURL(/\/library\?q=eno$/, { timeout: 15000 });
  });
}

test("a forgotten password is replaced by a new one", async ({ page }) => {
  const posted = await authService(page);

  await test.step("ask for the link", async () => {
    await page.goto("/auth/sign-in");
    await page.getByRole("link", { name: "Forgot password?" }).click();
    // Both views have an email field: wait for the one that asks for the link.
    const ask = page.getByRole("button", { name: "Email me a link" });
    await expect(ask).toBeVisible();
    await page.getByLabel("Email").fill(USER.email);
    await ask.click();
    await expect(page.getByRole("status")).toContainText(USER.email);
    expect(posted["/request-password-reset"]).toEqual({
      email: USER.email,
      redirectTo: "http://localhost:5175/auth/reset-password",
    });
  });

  await test.step("open the link and choose a password", async () => {
    await page.goto("/auth/reset-password?token=t1");
    await page.getByLabel("New password").fill(PASSWORD);
    await page.getByLabel("Confirm password").fill(PASSWORD);
    await page.getByRole("button", { name: "Save password" }).click();
    await expect(page.getByRole("status")).toHaveText(
      "Your new password is saved.",
    );
    expect(posted["/reset-password"]).toEqual({
      newPassword: PASSWORD,
      token: "t1",
    });
  });

  await test.step("sign in with it", async () => {
    await page.getByRole("link", { name: "Go to sign-in" }).click();
    await signIn(page);
    await expect(page.getByRole("link", { name: "Dashboard" })).toBeVisible({
      timeout: 15000,
    });
  });
});

test("signing out ends the session", async ({ page }) => {
  await authService(page, { signedIn: true });
  await page.goto("/settings/account");
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/auth\/sign-in/, { timeout: 15000 });

  await page.goto("/library");
  await expect(page).toHaveURL(/\/auth\/sign-in/, { timeout: 15000 });
});

test.describe("The next user of the same browser", () => {
  /** Gives each user one playlist, and tells whose token asked for something. */
  async function userApi(page: Page) {
    const askedBy: string[] = [];
    await page.context().route("**/api/v1/**", async (route) => {
      const token = route.request().headers().authorization ?? "nobody";
      askedBy.push(token);
      const path = new URL(route.request().url()).pathname;
      const name = token.endsWith(USER.id) ? "Mine" : "Of the next user";
      await route.fulfill(
        path === "/api/v1/playlists"
          ? {
              json: {
                data: [{ ...PLAYLISTS[0], name }],
                total: 1,
                limit: 50,
                offset: 0,
              },
            }
          : { status: 404, json: { error: { code: "NOT_FOUND" } } },
      );
    });
    return askedBy;
  }

  /** Marks what is in the page's memory. Only a page load clears it. */
  const markMemory = (page: Page) =>
    page.evaluate(() => Object.assign(window, { ofTheLastUser: true }));
  const memoryIsClear = (page: Page) =>
    expect
      .poll(() => page.evaluate(() => "ofTheLastUser" in window))
      .toBe(false);

  const WAYS_TO_LEAVE = [
    [
      "signed out",
      (page: Page) => page.getByRole("button", { name: "Sign out" }).click(),
    ],
    [
      "deleted the account",
      async (page: Page) => {
        await page.getByRole("button", { name: "Delete account" }).click();
        await page.getByLabel(`Type ${USER.email} to confirm`).fill(USER.email);
        await page.getByLabel("Your password").fill(PASSWORD);
        await page
          .getByRole("button", { name: "Delete account for good" })
          .click();
      },
    ],
  ] as const;

  for (const [how, leave] of WAYS_TO_LEAVE) {
    test(`gets nothing of the last one, who ${how}`, async ({ page }) => {
      const askedBy = await userApi(page);
      await authService(page, { signedIn: true });
      await page.goto("/playlists");
      await expect(page.getByText("Mine")).toBeVisible({ timeout: 15000 });
      // By the menu: a page load would clear the memory itself.
      await page.getByRole("link", { name: "Settings" }).click();
      await page.getByRole("link", { name: "Account" }).click();
      await markMemory(page);
      await leave(page);
      await expect(page).toHaveURL(/\/auth\/sign-in$/, { timeout: 15000 });
      await memoryIsClear(page);

      askedBy.length = 0;
      await signIn(page, PASSWORD, NEXT_USER);
      await page.getByRole("link", { name: "Playlists" }).click();
      await expect(page.getByText("Of the next user")).toBeVisible();
      await expect(page.getByText("Mine")).toHaveCount(0);
      expect(askedBy).not.toContain(`Bearer token-${USER.id}`);
    });

    test(`gets nothing in a second tab of the last one, who ${how}`, async ({
      page,
      context,
    }) => {
      const askedBy = await userApi(page);
      await authService(page, { signedIn: true });
      const other = await context.newPage();
      await other.goto("/playlists");
      await expect(other.getByText("Mine")).toBeVisible({ timeout: 15000 });
      await markMemory(other);

      await page.goto("/settings/account");
      await leave(page);
      await expect(other).toHaveURL(/\/auth\/sign-in$/, { timeout: 15000 });
      await memoryIsClear(other);

      askedBy.length = 0;
      await signIn(page, PASSWORD, NEXT_USER);
      await expect(page.getByRole("link", { name: "Dashboard" })).toBeVisible({
        timeout: 15000,
      });
      await other.goto("/playlists");
      await expect(other.getByText("Of the next user")).toBeVisible();
      await expect(other.getByText("Mine")).toHaveCount(0);
      expect(askedBy).not.toContain(`Bearer token-${USER.id}`);
    });
  }
});
