import { expect, test } from "@playwright/test";

/**
 * Auth smoke tests.
 *
 * Run with: pnpm --prefix web test:e2e:auth
 *
 * These tests run against a Vite dev server with VITE_NEON_AUTH_URL set.
 * Since no real auth service or API backend is running, we intercept
 * non-asset requests and return controlled responses.
 */

test.beforeEach(async ({ page }) => {
  // Intercept all non-asset requests. The Neon Auth SDK and the API both
  // make requests that would hang without a backend. Static assets (JS, CSS,
  // fonts) are served by Vite and must pass through.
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

    // The auth service answers a signed-out user with an empty session.
    if (url.includes("/auth/") || url.includes("/session")) {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(null),
      });
    }

    // Other API calls → 503 (no backend)
    return route.fulfill({
      status: 503,
      contentType: "application/json",
      body: JSON.stringify({ error: "Service unavailable" }),
    });
  });
});

test.describe("Auth Smoke", () => {
  test("unauthenticated user is redirected to login page", async ({
    page,
  }) => {
    await page.goto("/");
    await expect(page).toHaveURL(/\/auth\/sign-in/, { timeout: 15000 });
  });

  test("login page renders at /auth/sign-in", async ({ page }) => {
    await page.goto("/auth/sign-in");
    await expect(page.getByRole("button", { name: "Login" })).toBeVisible();
  });

  test("sign-up page renders at /auth/sign-up", async ({ page }) => {
    await page.goto("/auth/sign-up");
    await expect(page.getByLabel("Confirm Password")).toBeVisible();
    await expect(page).toHaveURL(/\/auth\/sign-up$/);
  });

  test("login redirect alias works", async ({ page }) => {
    await page.goto("/login");
    await expect(page).toHaveURL(/\/auth\/sign-in/, { timeout: 15000 });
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

test.describe("Signing in", () => {
  // The auth library reads the session twice after a sign-in, and drops the
  // first answer. The second read is the one that can fail.
  for (const [name, secondRead] of [
    ["the session reads work", "session"],
    ["the last session read comes back empty", "empty"],
    ["the last session read fails", "error"],
  ] as const) {
    test(`returns to the page the user came for when ${name}`, async ({
      page,
    }) => {
      let signedIn = false;
      let reads = 0;
      const session = {
        user: USER,
        session: {
          id: "s1",
          token: "token",
          userId: USER.id,
          expiresAt: new Date(Date.now() + 86_400_000).toISOString(),
        },
      };
      await page.route("http://localhost:9999/auth/**", async (route) => {
        const request = route.request();
        const url = request.url();
        let status = 200;
        let body: unknown = null;
        if (request.method() !== "OPTIONS") {
          if (url.includes("/sign-in/email")) {
            signedIn = true;
            body = { redirect: false, token: "token", user: USER };
          } else if (url.includes("/get-session") && signedIn) {
            reads += 1;
            // Slow enough for the second read to cancel the first.
            await new Promise((resolve) => setTimeout(resolve, 150));
            if (reads !== 2 || secondRead === "session") body = session;
            else if (secondRead === "error") status = 500;
          }
        }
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

      await page.goto("/library?q=eno");
      await page.getByLabel("Email").fill(USER.email);
      await page.getByLabel("Password", { exact: true }).fill("a-password-1");
      await page.getByRole("button", { name: "Login" }).click();

      await expect(page).toHaveURL(/\/library\?q=eno$/, { timeout: 15000 });
      await expect(page.getByRole("link", { name: "Dashboard" })).toBeVisible();
    });
  }
});
