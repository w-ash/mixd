import { useSearchParams } from "react-router";

import { authService } from "#/api/auth";
import { useAppleAvailable } from "#/hooks/useAppleAvailable";
import { useAuthCall } from "#/hooks/useAuthCall";
import { landingUrl } from "#/lib/return-path";

import { AppleButton } from "./AppleButton";

/** "Sign in with Apple", for the views with a password form above it. */
export function AppleSignIn() {
  const [searchParams] = useSearchParams();
  const redirectTo = searchParams.get("redirectTo");
  const isAvailable = useAppleAvailable();
  const signIn = useAuthCall(() =>
    authService().signIn.social({
      provider: "apple",
      callbackURL: landingUrl("signedIn", redirectTo),
      errorCallbackURL: landingUrl("apple", redirectTo),
    }),
  );
  if (!isAvailable) return null;

  return (
    <div className="space-y-4">
      <p className="text-center text-sm text-text-muted">or</p>
      <AppleButton
        label="Sign in with Apple"
        call={signIn}
        onClick={() => signIn.mutate()}
      />
    </div>
  );
}
