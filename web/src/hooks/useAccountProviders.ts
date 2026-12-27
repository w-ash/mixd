import { useQuery } from "@tanstack/react-query";

import { authService } from "#/api/auth";

/** The ways to sign in to an account: "credential" is a password, or "apple". */
export function useAccountProviders(userId: string, { enabled = true } = {}) {
  return useQuery({
    queryKey: ["auth", "accounts", userId],
    queryFn: async () => {
      const { data } = await authService().listAccounts();
      return data?.map(({ providerId }) => providerId) ?? [];
    },
    enabled,
  });
}

/** Whether to ask for a password. An unread list says yes: the safe side. */
export function useHasPassword(userId: string): boolean {
  const { data: providers } = useAccountProviders(userId);
  return providers?.includes("credential") ?? true;
}
