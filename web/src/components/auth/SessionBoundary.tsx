import { type ReactNode, useEffect, useState } from "react";

import { useAuthSession } from "#/hooks/useAuthSession";
import { loadPage } from "#/lib/page-load";

/**
 * Keeps what the app holds of one user from the next one. The first user it sees
 * owns the page; when the session ends or changes, here or in another tab, it
 * takes the app away and loads the page anew.
 *
 * The new page is never the address the user was on, which can name something of
 * theirs.
 */
export function SessionBoundary({ children }: { children: ReactNode }) {
  const { data } = useAuthSession();
  const userId = data?.user.id ?? null;
  const [ownerId, setOwnerId] = useState(userId);
  if (ownerId === null && userId !== null) setOwnerId(userId);

  const isOver = ownerId !== null && userId !== ownerId;
  const next = userId === null ? "/auth/sign-in" : "/";
  useEffect(() => {
    if (isOver) loadPage(next);
  }, [isOver, next]);

  return isOver ? null : children;
}
