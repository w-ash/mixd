import { ArrowRight } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router";

import { cn } from "#/lib/utils";

interface ViewAllLinkProps {
  to: string;
  className?: string;
  children: ReactNode;
}

/** Leads from a section that shows a few items to the page that has them all. */
export function ViewAllLink({ to, className, children }: ViewAllLinkProps) {
  return (
    <Link
      to={to}
      className={cn(
        "inline-flex items-center gap-1 text-sm text-text-muted transition-colors hover:text-primary",
        className,
      )}
    >
      {children}
      <ArrowRight className="size-3.5" aria-hidden="true" />
    </Link>
  );
}
