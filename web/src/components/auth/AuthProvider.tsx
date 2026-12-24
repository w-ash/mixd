import { NeonAuthUIProvider } from "@neondatabase/auth/react/ui";
import { type ReactNode, useCallback } from "react";
import { Link as RouterLink, useNavigate } from "react-router";

import { authClient, authEnabled } from "#/api/auth";
import { returnPath } from "#/lib/return-path";

function NeonAuthLink({
  href,
  children,
  ...props
}: {
  href: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <RouterLink to={href} {...props}>
      {children}
    </RouterLink>
  );
}

/** Mounts the auth views' provider. Without auth, it renders its children only. */
export function AuthProvider({ children }: { children: ReactNode }) {
  const routerNavigate = useNavigate();
  // The auth views call this when a sign-in succeeds. The session in memory can
  // still be empty then, and nothing reads it again. A page load does, so
  // leaving the auth views is a page load.
  const navigate = useCallback(
    (to: string) => {
      const { pathname } = window.location;
      // The login page saw the session first, and already left.
      if (!pathname.startsWith("/auth/")) return;
      if (to.startsWith("/auth/") && !to.startsWith(pathname)) {
        routerNavigate(to);
      } else {
        window.location.assign(returnPath(to));
      }
    },
    [routerNavigate],
  );
  // For a view that corrects its own URL, which happens before any sign-in.
  const replace = useCallback(
    (to: string) => routerNavigate(to, { replace: true }),
    [routerNavigate],
  );
  if (!authEnabled || !authClient) return children;

  return (
    <NeonAuthUIProvider
      authClient={authClient}
      credentials={{ confirmPassword: true }}
      navigate={navigate}
      replace={replace}
      Link={NeonAuthLink}
      redirectTo="/"
      defaultTheme="dark"
    >
      {children}
    </NeonAuthUIProvider>
  );
}
