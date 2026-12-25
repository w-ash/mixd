import { useNavigate } from "react-router";

import { authService } from "#/api/auth";
import { authErrorMessage } from "#/lib/auth-errors";
import { toasts } from "#/lib/toasts";

/** Ends the session and opens the sign-in page, or says why it can't. */
export function useSignOut(): () => Promise<void> {
  const navigate = useNavigate();
  return async () => {
    try {
      await authService().signOut();
      navigate("/auth/sign-in", { replace: true });
    } catch (error) {
      toasts.message("Failed to sign out", {
        description: authErrorMessage(error),
      });
    }
  };
}
