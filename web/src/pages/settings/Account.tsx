import { LogOut } from "lucide-react";
import { AppleLink } from "#/components/auth/AppleLink";
import { ChangeAddress } from "#/components/auth/ChangeAddress";
import { DeleteAccount } from "#/components/auth/DeleteAccount";
import { PageHeader } from "#/components/layout/PageHeader";
import { SectionHeader } from "#/components/shared/SectionHeader";
import { StatusIndicator } from "#/components/shared/StatusIndicator";
import { Button } from "#/components/ui/button";
import { Skeleton } from "#/components/ui/skeleton";
import { useAuthSession } from "#/hooks/useAuthSession";
import { signOut } from "#/lib/sign-out";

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
  const user = session?.user;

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
              <ChangeAddress user={user} />
            </div>
          </div>

          <AppleLink user={user} />

          <DeleteAccount user={user} />
        </div>
      )}
    </div>
  );
}
