import { useState } from "react";

import { authService } from "#/api/auth";
import { ConfirmationDialog } from "#/components/shared/ConfirmationDialog";
import { Button } from "#/components/ui/button";
import { useAccountProviders } from "#/hooks/useAccountProviders";
import { useAuthCall } from "#/hooks/useAuthCall";
import { loadPage } from "#/lib/page-load";

import { AuthError, AuthField } from "./AuthForm";

/**
 * Deletes the signed-in user's account. It takes the account's address, typed
 * out, and its password. For an account without one, the sign-in service asks
 * for a recent sign-in instead.
 */
export function DeleteAccount({
  user,
}: {
  user: { id: string; email: string };
}) {
  const [open, setOpen] = useState(false);
  const [address, setAddress] = useState("");
  const [password, setPassword] = useState("");
  const { data: providers } = useAccountProviders(user.id);
  // An unread list asks for the password too: the safe side.
  const hasPassword = providers?.includes("credential") ?? true;

  // The signal isn't passed on: a deletion that has begun must end the session.
  const remove = useAuthCall(async (body: { password?: string }) => {
    await authService().deleteUser(body);
    // The session is gone, but only a sign-out tells the other tabs.
    await authService()
      .signOut()
      .catch(() => undefined);
    loadPage("/auth/sign-in");
  });

  const handleOpenChange = (next: boolean) => {
    setOpen(next);
    if (next) return;
    setAddress("");
    setPassword("");
    remove.reset();
  };

  const isConfirmed =
    address.trim().toLowerCase() === user.email.toLowerCase() &&
    (!hasPassword || password !== "");

  return (
    <>
      <Button
        variant="ghost"
        className="-ml-4 text-text-muted mobile-tap-area"
        onClick={() => setOpen(true)}
      >
        Delete account
      </Button>
      <ConfirmationDialog
        open={open}
        onOpenChange={handleOpenChange}
        title="Delete your account"
        description="This deletes only your sign-in, for good. Your library, plays, playlists and connected services stay behind, out of reach, because a new account starts empty. To have them deleted too, ask the person who runs this mixd."
        confirmLabel="Delete account for good"
        destructive
        holdsWhilePending
        isPending={remove.isPending || remove.isSuccess}
        disabled={!isConfirmed}
        onConfirm={() => remove.mutate(hasPassword ? { password } : {})}
      >
        {/* No form, so Enter in a field does nothing. */}
        <div className="space-y-4 wrap-anywhere">
          <AuthField
            label={`Type ${user.email} to confirm`}
            name="confirm-address"
            value={address}
            onChange={(event) => setAddress(event.target.value)}
            inputMode="email"
            autoComplete="off"
            autoCapitalize="none"
            spellCheck={false}
          />
          {hasPassword && (
            <>
              {/* A password manager fills the address in here, not above. */}
              <input
                hidden
                readOnly
                autoComplete="username"
                value={user.email}
              />
              <AuthField
                label="Your password"
                name="password"
                type="password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                autoComplete="current-password"
              />
            </>
          )}
          {remove.error && <AuthError error={remove.error} />}
        </div>
      </ConfirmationDialog>
    </>
  );
}
