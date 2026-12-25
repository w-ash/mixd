import { useQuery } from "@tanstack/react-query";

import { authService } from "#/api/auth";

/**
 * Whether the sign-in service is set up for Apple.
 *
 * It has no list of its providers, so this asks for Apple's address and doesn't
 * go there. Anything but that address means no.
 */
export function useAppleAvailable(): boolean {
  const { data } = useQuery({
    queryKey: ["auth", "apple"],
    queryFn: async () => {
      const { data: answer } = await authService().signIn.social({
        provider: "apple",
        callbackURL: window.location.origin,
        disableRedirect: true,
      });
      return Boolean(answer?.url?.startsWith("https://appleid.apple.com/"));
    },
    staleTime: Number.POSITIVE_INFINITY,
    retry: false,
  });
  return data === true;
}
