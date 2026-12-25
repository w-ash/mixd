import { HttpResponse } from "msw";
import { Route, Routes, useLocation } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { authClient } from "#/api/auth";
import {
  answerSession,
  neverAnswers,
  signedIn,
  signedOut,
} from "#/test/auth-service";
import { renderWithProviders, screen, waitFor } from "#/test/test-utils";

import { AuthGuard } from "./AuthGuard";

vi.hoisted(() => vi.stubEnv("VITE_NEON_AUTH_URL", "http://auth.test/auth"));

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
});
