/**
 * The sign-in service, stubbed at the network. The client is the real one.
 *
 * A build without VITE_NEON_AUTH_URL has no client, so a test file that uses
 * this sets it before its imports run:
 *
 *   vi.hoisted(() => vi.stubEnv("VITE_NEON_AUTH_URL", "http://auth.test/auth"));
 */
import { delay, HttpResponse, type HttpResponseResolver, http } from "msw";
import { vi } from "vitest";

import { authClient } from "#/api/auth";

import { server } from "./setup";

/** Answers one endpoint of the service, such as `/sign-in/email`. */
export function answerAuth(path: string, resolver: HttpResponseResolver) {
  server.use(http.all(`http://auth.test/auth${path}`, resolver));
}

/**
 * Settles the session that the app sees. The client keeps its last answer from
 * test to test, so this makes it forget that one and read again.
 */
export async function answerSession(resolver: HttpResponseResolver) {
  if (!authClient) throw new Error("Set VITE_NEON_AUTH_URL first");
  const read = () => authClient?.$store.atoms.session.get();
  answerAuth("/sign-out", () => HttpResponse.json({ success: true }));
  answerAuth("/sign-in/social", () =>
    HttpResponse.json({ code: "PROVIDER_NOT_FOUND" }, { status: 404 }),
  );
  answerAuth("/get-session", signedOut);
  await authClient.signOut();
  // The client reads again 10 ms after a sign-out. That read must not come later
  // and cancel the one below.
  await delay(20);
  await read()?.refetch();
  answerAuth("/get-session", resolver);
  if (resolver === neverAnswers) {
    void read()?.refetch();
    await vi.waitUntil(() => read()?.isPending);
  } else {
    await read()?.refetch();
  }
}

export const neverAnswers: HttpResponseResolver = async () => {
  await delay("infinite");
};

/** Apple's page, as the service hands it out once Apple is set up. */
const APPLE_PAGE = "https://appleid.apple.com/auth/authorize?client_id=mixd";

/**
 * Sets Apple up at the service. `onAsk` gets what a click sends. The answer to
 * a click is an error, because jsdom can't leave the page.
 */
export function setUpApple(onAsk: (body: Record<string, unknown>) => void) {
  answerAuth("/sign-in/social", async ({ request }) => {
    const body = (await request.json()) as Record<string, unknown>;
    if (body.disableRedirect) {
      return HttpResponse.json({ url: APPLE_PAGE, redirect: false });
    }
    onAsk(body);
    return HttpResponse.json({}, { status: 500 });
  });
}

export const signedOut: HttpResponseResolver = () => HttpResponse.json(null);

/** A session of Ada, or of the user that `user` makes of her. */
export const sessionOf =
  (user: Record<string, unknown> = {}): HttpResponseResolver =>
  () =>
    HttpResponse.json({
      user: {
        id: "user-123",
        name: "Ada Lovelace",
        email: "ada@example.com",
        image: null,
        emailVerified: true,
        createdAt: "2025-01-01T00:00:00Z",
        updatedAt: "2025-01-01T00:00:00Z",
        ...user,
      },
      session: {
        id: "session-1",
        userId: user.id ?? "user-123",
        token: "jwt-token",
        expiresAt: "2099-01-01T00:00:00Z",
      },
    });

export const signedIn = sessionOf();
