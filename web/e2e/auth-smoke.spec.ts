import { expect, type Page, type Request, test } from "@playwright/test";

/**
 * Every way through the sign-in pages, up to the page the user asked for.
 *
 * Run with: pnpm --prefix web test:e2e:auth
 *
 * These tests run against a Vite dev server with VITE_NEON_AUTH_URL set.
 * Since no real auth service or API backend is running, we intercept
 * non-asset requests and return controlled responses.
 */

test.beforeEach(async ({ page }) => {
  // Intercept all non-asset requests: they would hang without a backend.
  // Static assets (JS, CSS, fonts) are served by Vite and must pass through.
  await page.route("**/*", async (route) => {
    const url = route.request().url();

    // Page navigations get the app. Vite proxies `/auth/…` to the backend.
    if (route.request().resourceType() === "document") {
      const app = await route.fetch({ url: new URL("/", url).href });
      return route.fulfill({ response: app });
    }
    // Static assets served by Vite — pass through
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
const PASSWORD = "a-password-1";

type SessionRead = "session" | "empty" | "error";

interface ServiceOptions {
  signedIn?: boolean;
  /** The n-th session read after a sign-in, from 1. The others give the session. */
  read?: { nth: number; gives: SessionRead };
  /** A browser that drops the cookie never gives the session back. */
  keepsSession?: boolean;
}

/** Stands in for the auth service, which is on another origin than the app. */
async function authService(
  page: Page,
  { signedIn = false, read, keepsSession = true }: ServiceOptions = {},
) {
  let reads = 0;
  /** What the app posted, by path. */
  const posted: Record<string, Record<string, unknown>> = {};
  const session = {
    user: USER,
    session: {
      id: "s1",
      token: "token",
      userId: USER.id,
      expiresAt: new Date(Date.now() + 86_400_000).toISOString(),
    },
  };

  async function answer(request: Request): Promise<[number, unknown]> {
    const path = new URL(request.url()).pathname.replace("/auth", "");
    if (request.method() === "POST") {
      posted[path] = (request.postDataJSON() ?? {}) as Record<string, unknown>;
    }
    switch (path) {
      case "/get-session": {
        if (!signedIn || !keepsSession) return [200, null];
        reads += 1;
        // Slow enough for the second read to cancel the first.
        await new Promise((resolve) => setTimeout(resolve, 150));
        const gives = reads === read?.nth ? read.gives : "session";
        if (gives === "error") return [500, null];
        return [200, gives === "session" ? session : null];
      }
      case "/sign-in/email":
        if (posted[path].password !== PASSWORD) {
          return [401, { code: "INVALID_EMAIL_OR_PASSWORD", message: "Invalid" }];
        }
        signedIn = true;
        return [200, { redirect: false, token: "token", user: USER }];
      case "/sign-up/email":
        signedIn = true;
        return [200, { token: "token", user: USER }];
      case "/sign-out":
        signedIn = false;
        return [200, { success: true }];
      case "/request-password-reset":
      case "/reset-password":
        return [200, { status: true }];
      default:
        return [404, null];
    }
  }

  await page.route("http://localhost:9999/auth/**", async (route) => {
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

async function signIn(page: Page, password = PASSWORD) {
  await page.getByLabel("Email").fill(USER.email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
}

test.describe("Signed out", () => {
  test.beforeEach(({ page }) => authService(page));

  test("a visitor is sent to sign in", async ({ page }) => {
    await page.goto("/");
    await expect(page).toHaveURL(/\/auth\/sign-in\?redirectTo=%2F$/, {
      timeout: 15000,
    });
    await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
  });

  test("the short address opens the sign-in page", async ({ page }) => {
    await page.goto("/login");
    await expect(page).toHaveURL(/\/auth\/sign-in/, { timeout: 15000 });
  });
});

test.describe("Signing in", () => {
  // The auth library reads the session twice after a sign-in, and drops the
  // first answer. The second read is the one that can fail.
  for (const [name, gives] of [
    ["the session reads work", "session"],
    ["the last session read comes back empty", "empty"],
    ["the last session read fails", "error"],
  ] as const) {
    test(`returns to the page the user came for when ${name}`, async ({
      page,
    }) => {
      await authService(page, { read: { nth: 2, gives } });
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
    await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
  });
});

test("signing up opens the page the user came for", async ({ page }) => {
  await authService(page);
  await page.goto("/library?q=eno");
  await page.getByRole("link", { name: "Create an account" }).click();
  await page.getByLabel("Name").fill(USER.name);
  await page.getByLabel("Email").fill(USER.email);
  await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
  await page.getByLabel("Confirm password").fill(PASSWORD);
  await page.getByRole("button", { name: "Create account" }).click();

  await expect(page).toHaveURL(/\/library\?q=eno$/, { timeout: 15000 });
});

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
