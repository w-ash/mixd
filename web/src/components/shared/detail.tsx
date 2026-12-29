/**
 * The stanzas every entity detail page is built from: a labelled metadata field,
 * and a left-accented section card that can be one the user opens. Shared so a
 * track and an artist read as the same kind of page.
 */

import { ChevronRight } from "lucide-react";

import { cn } from "#/lib/utils";

/** The row of facts under a detail page's header. Holds `DetailField`s. */
export function DetailFields({ children }: { children: React.ReactNode }) {
  return (
    <dl className="mb-6 flex empty:hidden flex-wrap gap-x-4 gap-y-2 lg:gap-x-6">
      {children}
    </dl>
  );
}

/** Labelled metadata field — a `<dt>`/`<dd>` pair for a detail page's `<dl>`. */
export function DetailField({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div>
      <dt className="text-xs font-medium uppercase tracking-wider text-text-faint">
        {label}
      </dt>
      <dd className="mt-0.5 text-sm text-text">{children}</dd>
    </div>
  );
}

const SECTION = "rounded-lg border-l-2 border-primary/30 bg-surface-sunken";
const SECTION_TITLE =
  "font-display text-xs font-medium uppercase tracking-wider text-text-muted";

/** Section card with heading. */
export function DetailSection({
  title,
  children,
  className,
}: {
  title: string;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <section className={cn(SECTION, "p-5", className)}>
      <h2 className={cn(SECTION_TITLE, "mb-3")}>{title}</h2>
      {children}
    </section>
  );
}

/** Section card that shows one line until the user opens it. */
export function DetailDisclosure({
  title,
  summary,
  isOpen,
  onOpenChange,
  ref,
  children,
}: {
  title: string;
  /** What the closed card says of its content. */
  summary: React.ReactNode;
  isOpen: boolean;
  onOpenChange: (isOpen: boolean) => void;
  ref?: React.Ref<HTMLDetailsElement>;
  children: React.ReactNode;
}) {
  return (
    <details
      ref={ref}
      open={isOpen}
      onToggle={(event) => onOpenChange(event.currentTarget.open)}
      className={cn(SECTION, "group scroll-mt-18 lg:scroll-mt-4")}
    >
      <summary className="flex min-h-11 cursor-pointer list-none flex-wrap items-center gap-x-3 gap-y-1 rounded-lg px-5 py-4 outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50 [&::-webkit-details-marker]:hidden">
        <ChevronRight
          aria-hidden="true"
          className="size-4 text-text-muted transition-transform group-open:rotate-90"
        />
        <h2 className={SECTION_TITLE}>{title}</h2>
        <span className="text-sm text-text-muted">{summary}</span>
      </summary>
      <div className="px-5 pb-5">{children}</div>
    </details>
  );
}
