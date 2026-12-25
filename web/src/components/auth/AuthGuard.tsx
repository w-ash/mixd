import { AlertTriangle } from "lucide-react";
import type { ReactNode } from "react";
import { Navigate, useLocation } from "react-router";

import { ApiError } from "#/api/client";
import {
  getGetSettingsApiV1SettingsGetQueryKey,
  useGetSettingsApiV1SettingsGet,
} from "#/api/generated/settings/settings";
import { Button } from "#/components/ui/button";
import { Skeleton } from "#/components/ui/skeleton";
import { useAuthSession } from "#/hooks/useAuthSession";
import { authErrorMessage } from "#/lib/auth-errors";
import { authPath } from "#/lib/return-path";
import { signOut } from "#/lib/sign-out";

/** What the sign-in service puts in the address on the way back from Apple. */
const SESSION_VERIFIER = "neon_auth_session_verifier";

function GuardNotice({
  title,
  children,
}: {
  title: string;
  children: ReactNode;
}) {
  return (
    <div
      role="alert"
      className="flex min-h-screen flex-col items-center justify-center gap-3 px-6 text-center text-sm text-text-muted [&>p]:max-w-sm"
    >
      <AlertTriangle className="size-8 text-destructive" />
      <h2 className="font-display text-lg font-medium text-text wrap-anywhere">
        {title}
      </h2>
      {children}
    </div>
  );
}

/** Tells a user whom mixd's API refuses, because their address is not on its list. */
function AllowedOnly({
  user,
  children,
}: {
  user: { id: string; email: string };
  children: ReactNode;
}) {
  const { error } = useGetSettingsApiV1SettingsGet({
    query: {
      queryKey: [...getGetSettingsApiV1SettingsGetQueryKey(), user.id],
      staleTime: Number.POSITIVE_INFINITY,
      // A query without data drops its error while it reads again, and the
      // notice below with it.
      refetchOnWindowFocus: false,
      refetchOnReconnect: false,
    },
  });
  // Only the allowlist answers this read with a 403.
  if (!(error instanceof ApiError && error.status === 403)) return children;

  return (
    <GuardNotice title={`mixd isn't open to ${user.email}`}>
      <p>
        If you have a mixd account, this isn't it. Sign out, sign in with that
        account's address and password, then choose Link Apple under Settings →
        Account.
      </p>
      <p>If you don't, ask the person who runs this mixd to let you in.</p>
      <Button onClick={signOut}>Sign out</Button>
    </GuardNotice>
  );
}

/**
 * Redirects unauthenticated users to /auth/sign-in, which brings them back here.
 * Only mounted when authEnabled is true (VITE_NEON_AUTH_URL is set).
 */
export function AuthGuard({ children }: { children: ReactNode }) {
  const { data, isPending, error } = useAuthSession();
  const { pathname, search } = useLocation();

  if (data) return <AllowedOnly user={data.user}>{children}</AllowedOnly>;

  if (isPending) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <Skeleton className="h-8 w-32" />
      </div>
    );
  }

  // A 401 is the answer for a signed-out user, not a fault. But on the way back
  // from linking Apple it can refuse the link of a user who is signed in.
  const isBackFromLink = new URLSearchParams(search).has(SESSION_VERIFIER);
  if (error && (error.status !== 401 || isBackFromLink)) {
    return (
      <GuardNotice
        title={
          isBackFromLink ? "Apple isn't linked yet" : "Authentication error"
        }
      >
        <p>{authErrorMessage(error)}</p>
        <Button onClick={() => window.location.reload()}>Try again</Button>
      </GuardNotice>
    );
  }

  // A verifier works once, so nobody comes back to an address that has one.
  const returnTo = isBackFromLink ? pathname : pathname + search;
  return <Navigate to={authPath("sign-in", returnTo)} replace />;
}
