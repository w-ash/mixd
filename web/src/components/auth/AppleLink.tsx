import { useQuery } from "@tanstack/react-query";
import { useRef } from "react";
import { useSearchParams } from "react-router";

import { authService, refreshSession, sendConfirmationCode } from "#/api/auth";
import { AlertBanner } from "#/components/shared/AlertBanner";
import { SectionHeader } from "#/components/shared/SectionHeader";
import { StatusIndicator } from "#/components/shared/StatusIndicator";
import { useAppleAvailable } from "#/hooks/useAppleAvailable";
import { useAuthCall } from "#/hooks/useAuthCall";
import { appleErrorMessage, authAnswer } from "#/lib/auth-errors";

import { AppleButton } from "./AppleButton";
import { ConfirmAddress } from "./ConfirmAddress";

interface AppleLinkProps {
  user: { id: string; email: string; emailVerified: boolean };
}

/**
 * Lets a signed-in user open this same account with Apple from now on. The
 * sign-in service links only to a confirmed address, so that comes first.
 */
export function AppleLink({ user }: AppleLinkProps) {
  const [searchParams] = useSearchParams();
  const isAvailable = useAppleAvailable();
  const { data: isLinked, isPending } = useQuery({
    queryKey: ["auth", "accounts", user.id],
    queryFn: async () => {
      const { data } = await authService().listAccounts();
      return Boolean(data?.some(({ providerId }) => providerId === "apple"));
    },
    enabled: isAvailable,
  });
  const box = useRef<HTMLElement>(null);
  const hasConfirmed = useRef(false);
  const link = useAuthCall<string>(async (_, signal) => {
    if (hasConfirmed.current) {
      // The link doesn't need this read, so it goes on when the read fails.
      const userId = await refreshSession(signal).catch(() => user.id);
      // SessionBoundary takes the page away from another user.
      if (userId !== user.id) return "leaving";
    }
    if (hasConfirmed.current || user.emailVerified) {
      const here = `${window.location.origin}/settings/account`;
      try {
        await authService().linkSocial({
          provider: "apple",
          callbackURL: here,
          errorCallbackURL: here,
          fetchOptions: { signal },
        });
        return "leaving";
      } catch (error) {
        // The session in memory can be older than what the service knows.
        const isUnconfirmed = authAnswer(error)?.code === "EMAIL_NOT_VERIFIED";
        if (hasConfirmed.current || !isUnconfirmed) throw error;
      }
    }
    await sendConfirmationCode(user.email);
    return "confirming";
  });
  /** Keeps the focus here when the code step goes. */
  const closeStep = (next: () => void) => {
    box.current?.focus();
    next();
  };
  // Linking twice does no harm, so an unread list doesn't hide the button.
  if (!isAvailable || isPending) return null;

  const problem = appleErrorMessage(searchParams.get("error"));

  return (
    <div className="space-y-3">
      <SectionHeader
        title="Sign in with Apple"
        description="Open this account with Face ID or your Apple Account, next to your password."
      />
      {problem && !isLinked && <AlertBanner title={problem} />}
      {isLinked ? (
        <StatusIndicator variant="success" label="Apple is linked" />
      ) : (
        <section
          ref={box}
          aria-label="Sign in with Apple"
          tabIndex={-1}
          className="max-w-xs outline-none"
        >
          {link.data === "confirming" ? (
            <ConfirmAddress
              email={user.email}
              onConfirmed={async () => {
                hasConfirmed.current = true;
                closeStep(link.mutate);
              }}
              onCancel={() => closeStep(link.reset)}
            />
          ) : (
            <AppleButton
              label="Link Apple"
              call={link}
              failure="Apple wasn't linked."
              onClick={() => link.mutate()}
            />
          )}
        </section>
      )}
    </div>
  );
}
