import { useState } from "react";
import { Navigate, useParams, useSearchParams } from "react-router";

import { AUTH_VIEWS } from "#/components/auth/auth-views";
import { AlertBanner } from "#/components/shared/AlertBanner";
import { MixdLogo } from "#/components/shared/MixdLogo";
import { useAuthSession } from "#/hooks/useAuthSession";
import { appleErrorMessage, authErrorMessage } from "#/lib/auth-errors";
import { authPath, returnPath } from "#/lib/return-path";

const NOT_KEPT =
  "You signed in, but this browser did not keep the sign-in. Update it (Safari needs version 26.2 or later), or allow cookies from other sites for mixd.";

const LINK_EXPIRED =
  "The link in that email no longer works. Sign in, and we'll send you a new one if you still need it.";

/** What went wrong on the way here, from what `landingUrl` put in the address. */
function arrivalProblem(address: URLSearchParams, sessionError: unknown) {
  if (address.has("signedIn")) {
    return sessionError ? authErrorMessage(sessionError) : NOT_KEPT;
  }
  const error = address.get("error");
  if (address.has("confirmed")) return error && LINK_EXPIRED;
  return address.has("apple") ? appleErrorMessage(error) : null;
}

/** The pages at /auth/…: sign in, sign up, forgotten password, new password. */
export function Login() {
  const { pathname = "" } = useParams();
  const [searchParams] = useSearchParams();
  const { data: session, isPending, error } = useAuthSession();
  // The session is read again whenever the user comes back to the tab. The page
  // stays as it is until that read ends, with what was typed.
  const [lastRead, setLastRead] = useState<{ error: unknown } | null>(null);
  if (!isPending && lastRead?.error !== error) setLastRead({ error });
  const redirectTo = searchParams.get("redirectTo");

  if (!Object.hasOwn(AUTH_VIEWS, pathname)) {
    return <Navigate to={authPath("sign-in", redirectTo)} replace />;
  }
  // A signed-in user can choose a new password too.
  if (session && !pathname.endsWith("-password")) {
    return <Navigate to={returnPath(redirectTo)} replace />;
  }

  const { lead, View } = AUTH_VIEWS[pathname];
  const isArriving = searchParams.has("signedIn") && !lastRead;
  const problem = !isArriving && arrivalProblem(searchParams, lastRead?.error);
  const isConfirmed = searchParams.has("confirmed") && !problem;

  return (
    <div className="flex min-h-screen justify-center bg-background pt-[12vh]">
      <title>Sign in — Mixd</title>
      <div className="w-full max-w-sm space-y-6 p-6">
        <div className="flex flex-col items-center gap-2 text-center">
          <MixdLogo size="lg" />
          <p className="text-sm text-muted-foreground">
            {isArriving
              ? "Signing you in…"
              : isConfirmed
                ? "Your address is confirmed. Sign in to continue."
                : lead}
          </p>
        </div>
        {problem && <AlertBanner title={problem} />}
        {!isArriving && <View key={pathname} />}
      </div>
      <span className="fixed right-3 bottom-3 font-mono text-[10px] text-text-faint/50">
        v{__APP_VERSION__} ({__BUILD_HASH__})
      </span>
    </div>
  );
}
