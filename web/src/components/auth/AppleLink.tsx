import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router";

import { authService } from "#/api/auth";
import { AlertBanner } from "#/components/shared/AlertBanner";
import { SectionHeader } from "#/components/shared/SectionHeader";
import { StatusIndicator } from "#/components/shared/StatusIndicator";
import { useAppleAvailable } from "#/hooks/useAppleAvailable";
import { appleErrorMessage } from "#/lib/auth-errors";

import { AppleButton } from "./AppleButton";

/** Lets a signed-in user open this same account with Apple from now on. */
export function AppleLink({ userId }: { userId: string }) {
  const [searchParams] = useSearchParams();
  const isAvailable = useAppleAvailable();
  const { data: isLinked, isPending } = useQuery({
    queryKey: ["auth", "accounts", userId],
    queryFn: async () => {
      const { data } = await authService().listAccounts();
      return Boolean(data?.some(({ providerId }) => providerId === "apple"));
    },
    enabled: isAvailable,
  });
  // Linking twice does no harm, so an unread list doesn't hide the button.
  if (!isAvailable || isPending) return null;

  const problem = appleErrorMessage(searchParams.get("error"));
  const here = `${window.location.origin}/settings/account`;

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
        <div className="max-w-xs">
          <AppleButton
            label="Link Apple"
            onGo={() =>
              authService().linkSocial({
                provider: "apple",
                callbackURL: here,
                errorCallbackURL: here,
              })
            }
          />
        </div>
      )}
    </div>
  );
}
