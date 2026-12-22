import type { ReactNode } from "react";
import { Link, type LinkProps } from "react-router";

/**
 * Truncating title link used as the headline of every list-row card
 * (TrackCard, PlaylistTrackCard, PlaylistCard, WorkflowCard). Centralizes
 * the type ramp + hover treatment so a design tweak hits one file.
 */
export interface TitleLinkProps {
  to: string;
  /** Forwards to react-router's view-transition handoff. */
  viewTransition?: boolean;
  /** Link state, for example `useBackLinkState()` on a list page. */
  state?: LinkProps["state"];
  children: ReactNode;
}

export function TitleLink({
  to,
  viewTransition,
  state,
  children,
}: TitleLinkProps) {
  return (
    <Link
      to={to}
      viewTransition={viewTransition}
      state={state}
      // Under touch, the target grows to 44px and the row keeps its height.
      className="block truncate font-display text-sm font-medium text-text transition-colors hover:text-primary pointer-coarse:-my-3 pointer-coarse:py-3"
    >
      {children}
    </Link>
  );
}
