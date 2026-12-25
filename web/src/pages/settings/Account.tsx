import { LogOut, Trash2 } from "lucide-react";
import { useState } from "react";
import { authService } from "#/api/auth";
import { AppleLink } from "#/components/auth/AppleLink";
import { PageHeader } from "#/components/layout/PageHeader";
import { DeleteAccountDialog } from "#/components/shared/DeleteAccountDialog";
import { SectionHeader } from "#/components/shared/SectionHeader";
import { StatusIndicator } from "#/components/shared/StatusIndicator";
import { Button } from "#/components/ui/button";
import { Skeleton } from "#/components/ui/skeleton";
import { useAuthSession } from "#/hooks/useAuthSession";
import { loadPage } from "#/lib/page-load";
import { signOut } from "#/lib/sign-out";
import { toasts } from "#/lib/toasts";

function AccountSkeleton() {
  return (
    <div className="space-y-8">
      <div className="space-y-3">
        <Skeleton className="h-3 w-20" />
        <div className="rounded-xl border border-border p-5">
          <div className="flex items-center gap-4">
            <Skeleton className="size-12 rounded-full" />
            <div className="space-y-2">
              <Skeleton className="h-4 w-32" />
              <Skeleton className="h-3 w-48" />
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

function UserAvatar({ name, image }: { name: string; image?: string | null }) {
  const initials = name
    .split(" ")
    .map((part) => part[0])
    .join("")
    .slice(0, 2)
    .toUpperCase();

  if (image) {
    return (
      <img
        src={image}
        alt={name}
        className="size-12 rounded-full object-cover"
      />
    );
  }

  return (
    <span
      className="flex size-12 items-center justify-center rounded-full bg-primary/15 font-display text-lg font-semibold text-primary"
      aria-hidden="true"
    >
      {initials}
    </span>
  );
}

export function Account() {
  const { data: session, isPending } = useAuthSession();
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [isDeleting, setIsDeleting] = useState(false);

  const user = session?.user;

  // Neon Auth (Better Auth) must have deleteUser enabled server-side.
  // The endpoint is implied by Neon Auth shipping DeleteAccountCard UI.
  const handleDeleteAccount = async () => {
    setIsDeleting(true);
    try {
      await authService().deleteUser();
      // The session is gone, but only a sign-out tells the other tabs.
      await authService()
        .signOut()
        .catch(() => undefined);
      loadPage("/auth/sign-in");
    } catch (error) {
      toasts.error("Failed to delete account", error);
      setIsDeleting(false);
    }
  };

  return (
    <div>
      <title>Account — Mixd</title>
      <PageHeader
        title="Account"
        description="Manage your profile and account settings."
      />

      {isPending && <AccountSkeleton />}

      {!isPending && user && (
        <div className="space-y-12">
          {/* Profile */}
          <div className="space-y-3">
            <SectionHeader title="Profile" />
            <div className="rounded-xl border border-border bg-surface-elevated shadow-elevated p-5">
              <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
                <div className="flex min-w-0 items-center gap-4">
                  <UserAvatar name={user.name} image={user.image} />
                  <div className="min-w-0">
                    <p className="truncate font-display text-sm font-semibold">
                      {user.name}
                    </p>
                    <p className="truncate font-mono text-sm text-text-muted">
                      {user.email}
                    </p>
                    <StatusIndicator
                      variant={user.emailVerified ? "success" : "warning"}
                      label={
                        user.emailVerified
                          ? "Address confirmed"
                          : "Address not confirmed"
                      }
                    />
                  </div>
                </div>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={signOut}
                  className="self-start lg:self-auto"
                >
                  <LogOut className="mr-1.5 size-3.5" />
                  Sign out
                </Button>
              </div>
            </div>
          </div>

          <AppleLink user={user} />

          {/* Danger Zone */}
          <div className="space-y-3">
            <SectionHeader
              title="Danger Zone"
              description="Irreversible actions that affect your account."
            />
            <div className="rounded-xl border border-border border-l-2 border-l-destructive/40 bg-surface-elevated shadow-elevated p-5">
              <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
                <div className="min-w-0">
                  <h3 className="font-display text-sm font-semibold text-destructive">
                    Delete account
                  </h3>
                  <p className="mt-0.5 text-sm text-text-muted">
                    Delete your sign-in for good. Your playlists and listening
                    history are not deleted with it.
                  </p>
                </div>
                <Button
                  variant="destructive"
                  size="sm"
                  onClick={() => setDeleteOpen(true)}
                  className="self-start lg:self-auto"
                >
                  <Trash2 className="mr-1.5 size-3.5" />
                  Delete account
                </Button>
              </div>
            </div>
          </div>

          <DeleteAccountDialog
            open={deleteOpen}
            onOpenChange={setDeleteOpen}
            user={user}
            isPending={isDeleting}
            onConfirm={handleDeleteAccount}
          />
        </div>
      )}
    </div>
  );
}
