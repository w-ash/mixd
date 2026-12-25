import { useMutation } from "@tanstack/react-query";
import { useEffect, useRef } from "react";

/**
 * A call to the sign-in service. The caller shows its error; no toast does.
 *
 * `signal` ends the call when the component goes. Without it, the answer could
 * still take a user who has moved on to Apple or into an account.
 */
export function useAuthCall<TData, TVariables = void>(
  call: (variables: TVariables, signal: AbortSignal) => Promise<TData>,
) {
  const mounted = useRef(new AbortController());
  useEffect(() => {
    const controller = new AbortController();
    mounted.current = controller;
    return () => controller.abort();
  }, []);

  return useMutation({
    mutationFn: (variables: TVariables) =>
      call(variables, mounted.current.signal),
    // Offline, the call fails and says so. By default it would wait.
    networkMode: "always",
    // A call holds what was typed, a password too. Let go of it with the form.
    gcTime: 0,
    meta: { suppressErrorToast: true },
  });
}
