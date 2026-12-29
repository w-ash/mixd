import { ArrowLeft } from "lucide-react";
import type { ReactNode } from "react";
import { Link, parsePath, useLocation } from "react-router";

interface BackLinkState {
  /** Path and query of the page that the link was on. */
  from: string;
}

/**
 * Link state that lets a detail page's {@link BackLink} return to this list as
 * it is now, filters and page included. Pass it as `state` on the list's links.
 */
export function useBackLinkState(): BackLinkState {
  const { pathname, search } = useLocation();
  return { from: pathname + search };
}

interface BackLinkProps {
  /** The list this page belongs to. */
  to: string;
  children: ReactNode;
  /** Other pages that link here, by the start of their path, each with its name. */
  origins?: Readonly<Record<string, string>>;
}

/**
 * Consistent back-navigation link used on detail pages.
 * Renders an ArrowLeft icon + label, positioned above PageHeader.
 */
export function BackLink({ to, children, origins = {} }: BackLinkProps) {
  const state = useLocation().state as Partial<BackLinkState> | null;
  const from = state?.from;
  const cameFromList =
    from !== undefined && parsePath(from).pathname === parsePath(to).pathname;
  const origin = Object.keys(origins).find((path) => from?.startsWith(path));

  return (
    <Link
      to={from && (cameFromList || origin) ? from : to}
      className="mb-4 inline-flex items-center gap-1.5 pointer-coarse:-mt-3 pointer-coarse:mb-1 pointer-coarse:py-3 text-sm text-text-muted hover:text-text transition-colors"
    >
      <ArrowLeft className="size-3.5" />
      {origin ? origins[origin] : children}
    </Link>
  );
}
