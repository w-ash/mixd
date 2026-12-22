import { X } from "lucide-react";
import { type ComponentProps, type ReactNode, useId } from "react";

import { IconButton } from "#/components/ui/icon-button";
import { Input } from "#/components/ui/input";
import { cn } from "#/lib/utils";

interface SearchInputProps
  extends Omit<
    ComponentProps<typeof Input>,
    "id" | "type" | "value" | "onChange"
  > {
  value: string;
  onChange: (next: string) => void;
  /** Muted icon before the text. */
  icon?: ReactNode;
  /** Shown at the end of the box while it is empty and has no focus. */
  hint?: ReactNode;
}

/** Search box with a button that clears it. Escape clears it too. */
export function SearchInput({
  value,
  onChange,
  onKeyDown,
  icon,
  hint,
  className,
  ...props
}: SearchInputProps) {
  const id = useId();
  const isEmpty = value === "";

  return (
    <div className="relative">
      {/* Under touch, a tap just above or below the box also focuses it. */}
      <label
        htmlFor={id}
        className="mobile-tap-area isolate block after:-z-1 after:min-w-full"
      >
        {icon && (
          <span className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-text-muted">
            {icon}
          </span>
        )}
        <Input
          id={id}
          type="search"
          value={value}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={(e) => {
            onKeyDown?.(e);
            if (e.key === "Escape" && !isEmpty) {
              e.preventDefault();
              onChange("");
            }
          }}
          className={cn(
            "peer text-ellipsis [&::-webkit-search-cancel-button]:hidden",
            icon && "pl-9",
            !isEmpty && "pr-9",
            className,
          )}
          {...props}
        />
        {isEmpty && hint}
      </label>
      {!isEmpty && (
        <div className="absolute top-1/2 right-1.5 flex -translate-y-1/2">
          <IconButton
            label="Clear search text"
            size="icon-xs"
            className="text-text-muted"
            // A press must not take the focus, which would search for the old text.
            onMouseDown={(event) => event.preventDefault()}
            onClick={() => {
              onChange("");
              document.getElementById(id)?.focus();
            }}
          >
            <X />
          </IconButton>
        </div>
      )}
    </div>
  );
}
