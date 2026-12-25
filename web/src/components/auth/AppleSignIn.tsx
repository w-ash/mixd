import { useSearchParams } from "react-router";

import { authService } from "#/api/auth";
import { useAppleAvailable } from "#/hooks/useAppleAvailable";
import { authPath, signedInUrl } from "#/lib/return-path";

import { AppleButton } from "./AppleButton";

/** "Sign in with Apple", for the views with a password form above it. */
export function AppleSignIn() {
  const [searchParams] = useSearchParams();
  const redirectTo = searchParams.get("redirectTo");
  if (!useAppleAvailable()) return null;

  return (
    <div className="space-y-4">
      <p className="text-center text-sm text-text-muted">or</p>
      <AppleButton
        label="Sign in with Apple"
        onGo={() =>
          authService().signIn.social({
            provider: "apple",
            callbackURL: signedInUrl(redirectTo),
            errorCallbackURL:
              window.location.origin + authPath("sign-in", redirectTo),
          })
        }
      />
    </div>
  );
}
