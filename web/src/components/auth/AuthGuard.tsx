import { AlertTriangle } from "lucide-react";
import type { ReactNode } from "react";
import { Navigate, useLocation } from "react-router";

import { Button } from "#/components/ui/button";
import { Skeleton } from "#/components/ui/skeleton";
import { useAuthSession } from "#/hooks/useAuthSession";
import { authErrorMessage } from "#/lib/auth-errors";
import { authPath } from "#/lib/return-path";

/**
 * Redirects unauthenticated users to /auth/sign-in, which brings them back here.
 * Only mounted when authEnabled is true (VITE_NEON_AUTH_URL is set).
 */
export function AuthGuard({ children }: { children: ReactNode }) {
  const { data, isPending, error } = useAuthSession();
  const { pathname, search } = useLocation();

  if (data) return children;

  if (isPending) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <Skeleton className="h-8 w-32" />
      </div>
    );
  }

  // A 401 is the answer for a signed-out user, not a fault.
  if (error && error.status !== 401) {
    return (
      <div
        role="alert"
        className="flex min-h-screen flex-col items-center justify-center gap-3 text-center"
      >
        <AlertTriangle className="size-8 text-destructive" />
        <h2 className="font-display text-lg font-medium text-text">
          Authentication error
        </h2>
        <p className="max-w-sm text-sm text-text-muted">
          {authErrorMessage(error)}
        </p>
        <Button onClick={() => window.location.reload()}>Try again</Button>
      </div>
    );
  }

  return <Navigate to={authPath("sign-in", pathname + search)} replace />;
}
