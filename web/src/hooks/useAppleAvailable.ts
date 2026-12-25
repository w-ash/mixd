import { useHealthCheckApiV1HealthGet } from "#/api/generated/health/health";

/**
 * Whether this mixd is set up for Sign in with Apple: its `APPLE_SIGN_IN` setting.
 *
 * The sign-in service has no list of its providers, and each question to it
 * would start a sign-in, which ends one that waits at Apple in another tab.
 */
export function useAppleAvailable(): boolean {
  const { data } = useHealthCheckApiV1HealthGet(undefined, {
    query: { staleTime: Number.POSITIVE_INFINITY },
  });
  const health = data?.data as { apple_sign_in?: boolean } | undefined;
  return health?.apple_sign_in === true;
}
