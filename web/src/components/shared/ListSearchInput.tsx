import { useRef } from "react";

import { SearchInput } from "#/components/shared/SearchInput";
import { useDelayedText } from "#/hooks/useDelayedText";
import { useKeyboardShortcut } from "#/hooks/useKeyboardShortcut";

interface ListSearchInputProps {
  /** The applied search text. */
  value: string;
  /** Called when the user pauses, presses Enter, leaves, or clears the box. */
  onChange: (next: string) => void;
  placeholder: string;
  ariaLabel: string;
}

/**
 * Search box for list pages. `/` focuses it. The typed text shows at once, and
 * reaches `onChange` after a short pause. Render one per page.
 */
export function ListSearchInput({
  value,
  onChange,
  placeholder,
  ariaLabel,
}: ListSearchInputProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  useKeyboardShortcut(["/"], () => inputRef.current?.focus());
  const { text, type, flush } = useDelayedText(value, onChange);

  return (
    <div className="min-w-40 flex-1">
      <SearchInput
        ref={inputRef}
        value={text}
        onChange={type}
        onKeyDown={(e) => {
          if (e.key === "Enter") flush();
        }}
        onBlur={flush}
        placeholder={placeholder}
        aria-label={ariaLabel}
        aria-keyshortcuts="/"
        className="pointer-fine:pr-9"
        hint={
          <span
            aria-hidden="true"
            className="pointer-events-none absolute top-1/2 right-2 flex size-5 -translate-y-1/2 items-center justify-center rounded-sm border border-border font-mono text-xs text-text-muted peer-focus:hidden pointer-coarse:hidden"
          >
            /
          </span>
        }
      />
    </div>
  );
}
