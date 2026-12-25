import { Navigate, useParams, useSearchParams } from "react-router";

import { AUTH_VIEWS } from "#/components/auth/auth-views";
import { AlertBanner } from "#/components/shared/AlertBanner";
import { MixdLogo } from "#/components/shared/MixdLogo";
import { useAuthSession } from "#/hooks/useAuthSession";
import { appleErrorMessage, authErrorMessage } from "#/lib/auth-errors";
import { authPath, returnPath } from "#/lib/return-path";

const NOT_KEPT =
  "You signed in, but this browser did not keep the sign-in. Update it (Safari needs version 26.2 or later), or allow cookies from other sites for mixd.";

/** The pages at /auth/…: sign in, sign up, forgotten password, new password. */
export function Login() {
  const { pathname = "" } = useParams();
  const [searchParams] = useSearchParams();
  const { data: session, isPending, error } = useAuthSession();
  const redirectTo = searchParams.get("redirectTo");

  if (!Object.hasOwn(AUTH_VIEWS, pathname)) {
    return <Navigate to={authPath("sign-in", redirectTo)} replace />;
  }
  // A link from a password email counts for a signed-in user too.
  if (session && pathname !== "reset-password") {
    return <Navigate to={returnPath(redirectTo)} replace />;
  }

  const { lead, View } = AUTH_VIEWS[pathname];
  const hasSignedIn = searchParams.has("signedIn");
  // A password link that has expired comes back with an `error` of its own.
  const appleProblem =
    pathname === "sign-in" && appleErrorMessage(searchParams.get("error"));

  return (
    <div className="flex min-h-screen justify-center bg-background pt-[12vh]">
      <title>Sign in — Mixd</title>
      <div className="w-full max-w-sm space-y-6 p-6">
        <div className="flex flex-col items-center gap-2 text-center">
          <MixdLogo size="lg" />
          <p className="text-sm text-muted-foreground">
            {hasSignedIn && isPending ? "Signing you in…" : lead}
          </p>
        </div>
        {hasSignedIn && !isPending && (
          <AlertBanner title={error ? authErrorMessage(error) : NOT_KEPT} />
        )}
        {appleProblem && <AlertBanner title={appleProblem} />}
        {!(hasSignedIn && isPending) && <View key={pathname} />}
      </div>
      <span className="fixed right-3 bottom-3 font-mono text-[10px] text-text-faint/50">
        v{__APP_VERSION__} ({__BUILD_HASH__})
      </span>
    </div>
  );
}
