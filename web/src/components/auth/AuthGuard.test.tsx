import { delay, HttpResponse, http } from "msw";
import { act } from "react";
import { Route, Routes, useLocation } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { authClient } from "#/api/auth";
import {
  answerSession,
  neverAnswers,
  signedIn,
  signedOut,
} from "#/test/auth-service";
import { server } from "#/test/setup";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
} from "#/test/test-utils";

import { AuthGuard } from "./AuthGuard";

vi.hoisted(() => vi.stubEnv("VITE_NEON_AUTH_URL", "http://auth.test/auth"));

// jsdom can't load a page. That the page load comes is tested in the browser.
const loadPage = vi.hoisted(() => vi.fn());
vi.mock("#/lib/page-load", () => ({ loadPage }));

function SignInPage() {
  return <div>Sign-in page{useLocation().search}</div>;
}

/** Guard a page at "/" next to the sign-in route the guard redirects to. */
function renderGuardedApp(url = "/") {
  return renderWithProviders(
    <Routes>
      <Route
        path="/"
        element={
          <AuthGuard>
            <div>Protected content</div>
          </AuthGuard>
        }
      />
      <Route path="/auth/sign-in" element={<SignInPage />} />
    </Routes>,
    { routerProps: { initialEntries: [url] } },
  );
}

describe("AuthGuard", () => {
  it("waits while the session is read", async () => {
    await answerSession(neverAnswers);
    renderGuardedApp();

    expect(screen.queryByText("Protected content")).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    // A session still resolving is not a signed-out user: no redirect yet.
    expect(screen.queryByText(/Sign-in page/)).not.toBeInTheDocument();
  });

  it("offers a new try when the service has a problem", async () => {
    await answerSession(() => HttpResponse.json({}, { status: 500 }));
    renderGuardedApp();

    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent(
        "The sign-in service had a problem. Try again in a moment.",
      ),
    );
    expect(
      screen.getByRole("button", { name: "Try again" }),
    ).toBeInTheDocument();
  });

  it.each([
    ["has no session", signedOut],
    ["gets a 401", () => HttpResponse.json({}, { status: 401 })],
  ])("sends a user who %s to sign in and come back", async (_name, answer) => {
    await answerSession(answer);
    renderGuardedApp("/?tab=plays");

    expect(
      await screen.findByText("Sign-in page?redirectTo=%2F%3Ftab%3Dplays"),
    ).toBeInTheDocument();
    expect(screen.queryByText("Protected content")).not.toBeInTheDocument();
  });

  it("doesn't take a refused link to Apple for a signed-out user", async () => {
    await answerSession(() =>
      HttpResponse.json({ code: "LINK_SESSION_NOT_FOUND" }, { status: 401 }),
    );
    renderGuardedApp("/?neon_auth_session_verifier=v1");

    expect(
      await screen.findByRole("button", { name: "Try again" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "Apple isn't linked yet" }),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Sign-in page/)).not.toBeInTheDocument();
  });

  it("doesn't bring a used link to Apple back after the sign-in", async () => {
    await answerSession(signedOut);
    renderGuardedApp("/?neon_auth_session_verifier=v1");

    expect(
      await screen.findByText("Sign-in page?redirectTo=%2F"),
    ).toBeInTheDocument();
  });

  it("shows the page to a signed-in user", async () => {
    await answerSession(signedIn);
    renderGuardedApp();

    expect(await screen.findByText("Protected content")).toBeInTheDocument();
  });

  it("keeps the page when a later session check fails", async () => {
    await answerSession(signedIn);
    // The client answers from memory for a minute, so the fault goes in here.
    const session = authClient?.$store.atoms.session;
    session?.set({ ...session.get(), error: new Error("Timeout") });
    renderGuardedApp();

    expect(screen.getByText("Protected content")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("tells a user who isn't on the list what to do, and signs them out", async () => {
    server.use(
      http.get("*/api/v1/settings", () =>
        HttpResponse.json(
          { error: { code: "FORBIDDEN", message: "Not authorized" } },
          { status: 403 },
        ),
      ),
    );
    await answerSession(signedIn);
    renderGuardedApp();

    expect(await screen.findByRole("alert")).toHaveTextContent(
      /mixd isn't open to ada@example\.com.*choose Link Apple/,
    );
    expect(screen.queryByText("Protected content")).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));
    await waitFor(() => expect(loadPage).toHaveBeenCalledWith("/auth/sign-in"));
  });

  it("keeps that notice when the user comes back to the tab", async () => {
    const onAsk = vi.fn();
    server.use(
      http.get("*/api/v1/settings", async () => {
        onAsk();
        if (onAsk.mock.calls.length > 1) await delay("infinite");
        return HttpResponse.json(
          { error: { code: "FORBIDDEN", message: "Not authorized" } },
          { status: 403 },
        );
      }),
    );
    await answerSession(signedIn);
    renderGuardedApp();
    await screen.findByText(/mixd isn't open to/);

    // A new read of the settings would bring the page back until it ends.
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange", { bubbles: true }));
      window.dispatchEvent(new Event("offline"));
      window.dispatchEvent(new Event("online"));
      await delay(0);
    });

    expect(screen.getByText(/mixd isn't open to/)).toBeInTheDocument();
    expect(screen.queryByText("Protected content")).not.toBeInTheDocument();
  });

  it("keeps the page when mixd's API has a problem", async () => {
    let asked = false;
    server.use(
      http.get("*/api/v1/settings", () => {
        asked = true;
        return HttpResponse.json(
          { error: { code: "NOT_FOUND", message: "Gone" } },
          { status: 404 },
        );
      }),
    );
    await answerSession(signedIn);
    renderGuardedApp();

    await waitFor(() => expect(asked).toBe(true));
    expect(screen.getByText("Protected content")).toBeInTheDocument();
  });
});
