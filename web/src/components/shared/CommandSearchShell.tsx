import { Command } from "cmdk";
import { type LucideIcon, Search } from "lucide-react";
import { type ReactNode, useEffect, useRef } from "react";

import { cn } from "#/lib/utils";

interface CommandSearchShellProps {
  search: string;
  onSearchChange: (search: string) => void;
  placeholder: string;
  icon?: LucideIcon;
  autoFocus?: boolean;
  /** cmdk `loop` — wrap keyboard navigation at the list ends. */
  loop?: boolean;
  className?: string;
  inputClassName?: string;
  /** `Command.List` height/overflow classes. */
  listClassName?: string;
  /** Shown in the list while it has no items: a prompt or an empty state. */
  emptyMessage?: string;
  /** Shows "Searching…" in place of `emptyMessage`. */
  isLoading?: boolean;
  /** `CommandSearchItem`s. */
  children: ReactNode;
}

/**
 * The look and focus behavior that every `cmdk` search picker shares. The caller
 * owns the search text and the query, and renders the results as items.
 */
export function CommandSearchShell({
  search,
  onSearchChange,
  placeholder,
  icon: Icon = Search,
  autoFocus = true,
  loop,
  className,
  inputClassName,
  listClassName = "max-h-60",
  emptyMessage,
  isLoading = false,
  children,
}: CommandSearchShellProps) {
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (autoFocus) inputRef.current?.focus();
  }, [autoFocus]);

  const messageClass = "p-4 text-center text-sm text-text-muted";

  return (
    <Command
      className={cn(
        "rounded-lg border border-border-muted bg-surface",
        className,
      )}
      shouldFilter={false}
      loop={loop}
    >
      <div className="flex items-center gap-2 border-b border-border-muted px-3">
        <Icon className="size-4 shrink-0 text-text-muted" />
        <Command.Input
          ref={inputRef}
          value={search}
          onValueChange={onSearchChange}
          placeholder={placeholder}
          className={cn(
            "flex h-10 w-full bg-transparent text-sm text-text outline-none placeholder:text-text-faint",
            inputClassName,
          )}
        />
      </div>
      <Command.List className={cn("overflow-y-auto p-1", listClassName)}>
        {isLoading ? (
          <Command.Loading className={messageClass}>Searching…</Command.Loading>
        ) : (
          emptyMessage && (
            <Command.Empty className={messageClass}>
              {emptyMessage}
            </Command.Empty>
          )
        )}
        {children}
      </Command.List>
    </Command>
  );
}

/** One result in a `CommandSearchShell`. */
export function CommandSearchItem({
  className,
  ...props
}: React.ComponentProps<typeof Command.Item>) {
  return (
    <Command.Item
      // Keeps the focus in the input, so the user can go on typing.
      onMouseDown={(event) => event.preventDefault()}
      className={cn(
        "flex cursor-pointer items-center gap-3 rounded-md px-3 py-2 pointer-coarse:min-h-11 text-sm hover:bg-accent aria-selected:bg-accent",
        className,
      )}
      {...props}
    />
  );
}
