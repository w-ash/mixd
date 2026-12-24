import { afterEach, describe, expect, it, vi } from "vitest";

// vi.hoisted runs before vi.mock hoisting — safe to reference in factory
const { mockUseAuthenticate } = vi.hoisted(() => ({
  mockUseAuthenticate: vi.fn(),
}));

vi.mock("@neondatabase/auth/react/ui", () => ({
  useAuthenticate: mockUseAuthenticate,
}));

import { Route, Routes, useLocation } from "react-router";

import { renderWithProviders, screen } from "#/test/test-utils";

import { AuthGuard } from "./AuthGuard";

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
  afterEach(() => {
    mockUseAuthenticate.mockReset();
  });

  it("renders skeleton while authentication is pending", () => {
    mockUseAuthenticate.mockReturnValue({
      data: undefined,
      isPending: true,
      error: null,
    });

    renderGuardedApp();

    expect(screen.queryByText("Protected content")).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    // A session still resolving is not a signed-out user: no redirect yet.
    expect(screen.queryByText(/Sign-in page/)).not.toBeInTheDocument();
  });

  it("shows error alert when auth fails", () => {
    mockUseAuthenticate.mockReturnValue({
      data: null,
      isPending: false,
      error: new Error("Network timeout"),
    });

    renderWithProviders(
      <AuthGuard>
        <div>Protected content</div>
      </AuthGuard>,
    );

    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(screen.getByText("Authentication error")).toBeInTheDocument();
    expect(screen.getByText("Network timeout")).toBeInTheDocument();
    expect(screen.getByText("Try again")).toBeInTheDocument();
  });

  it("redirects to sign-in, which knows the page to come back to", () => {
    mockUseAuthenticate.mockReturnValue({
      data: null,
      isPending: false,
      error: null,
    });

    renderGuardedApp("/?tab=plays");

    expect(
      screen.getByText("Sign-in page?redirectTo=%2F%3Ftab%3Dplays"),
    ).toBeInTheDocument();
    expect(screen.queryByText("Protected content")).not.toBeInTheDocument();
  });

  it("renders children when authenticated", () => {
    mockUseAuthenticate.mockReturnValue({
      data: { sub: "user-123" },
      isPending: false,
      error: null,
    });

    renderWithProviders(
      <AuthGuard>
        <div>Protected content</div>
      </AuthGuard>,
    );

    expect(screen.getByText("Protected content")).toBeInTheDocument();
  });
});
