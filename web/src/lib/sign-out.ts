import { authService } from "#/api/auth";
import { authErrorMessage } from "#/lib/auth-errors";
import { loadPage } from "#/lib/page-load";
import { toasts } from "#/lib/toasts";

/** Ends the session and opens the sign-in page, or says why it can't. */
export async function signOut() {
  try {
    await authService().signOut();
    loadPage("/auth/sign-in");
  } catch (error) {
    toasts.message("Failed to sign out", {
      description: authErrorMessage(error),
    });
  }
}
