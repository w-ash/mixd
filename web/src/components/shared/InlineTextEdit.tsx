import { Pencil } from "lucide-react";
import {
  type KeyboardEvent,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";

import { formatApiError, toasts } from "#/lib/toasts";
import { cn } from "#/lib/utils";

interface InlineTextEditProps {
  value: string;
  /** Names the field, for example "Playlist name". */
  label: string;
  /** Shown in place of an empty value. */
  placeholder?: string;
  /** Returns why the text is refused, or undefined to accept it. */
  validate?: (text: string) => string | undefined;
  /** Saves the text. A rejection keeps the field open, with the reason. */
  onSave: (text: string) => Promise<unknown>;
}

/** The field sets one paragraph, so line breaks and outer spaces go. */
const tidy = (text: string) => text.replace(/\s+/g, " ").trim();

const WRAPPER = "-my-1 -ml-2 block pointer-coarse:-my-2.5";

/** The text and the field share this box, so the text stays put when it opens. */
const BOX =
  "block w-fit max-w-full rounded-md py-1 pr-8 pl-2 text-left whitespace-pre-wrap wrap-anywhere pointer-coarse:py-2.5";

const SIZER = cn(BOX, "invisible col-start-1 row-start-1");

/**
 * Text that is edited where it is read. It takes the type style of the element
 * around it, and looks like plain text until it is hovered or focused.
 *
 * Enter or leaving the field saves. Escape restores.
 */
export function InlineTextEdit({
  value,
  label,
  placeholder = "",
  validate,
  onSave,
}: InlineTextEditProps) {
  const id = useId();
  /** `opened` is the text before the edit, whatever `value` becomes meanwhile. */
  const [edit, setEdit] = useState<{ opened: string; draft: string } | null>(
    null,
  );
  const [refusal, setRefusal] = useState<string>();
  const [isSaving, setIsSaving] = useState(false);
  const textRef = useRef<HTMLButtonElement>(null);
  const fieldRef = useRef<HTMLTextAreaElement>(null);
  const returnsFocus = useRef(false);
  const isMounted = useRef(false);
  const isEditing = edit !== null;

  useEffect(() => {
    isMounted.current = true;
    return () => {
      isMounted.current = false;
    };
  }, []);

  useLayoutEffect(() => {
    const field = fieldRef.current;
    if (isEditing) {
      field?.focus();
      field?.setSelectionRange(field.value.length, field.value.length);
    } else if (returnsFocus.current) {
      textRef.current?.focus();
    }
  }, [isEditing]);

  function close() {
    returnsFocus.current = document.activeElement === fieldRef.current;
    setRefusal(undefined);
    setEdit(null);
  }

  async function save() {
    if (!edit || isSaving) return;
    const text = tidy(edit.draft);
    if (text === tidy(edit.opened)) return close();
    const reason = validate?.(text);
    setRefusal(reason);
    if (reason) return;

    setIsSaving(true);
    try {
      await onSave(text);
      close();
    } catch (error) {
      if (!isMounted.current) {
        toasts.error(`Couldn't save the ${label.toLowerCase()}`, error);
        return;
      }
      const { title, description } = formatApiError(error);
      setRefusal(description ?? title);
    } finally {
      setIsSaving(false);
    }
  }

  function handleKeyDown(event: KeyboardEvent) {
    if (event.nativeEvent.isComposing) return;
    if (event.key === "Enter") {
      event.preventDefault();
      void save();
    }
    if (event.key === "Escape") {
      event.preventDefault();
      if (!isSaving) close();
    }
  }

  if (!edit) {
    return (
      <span className={WRAPPER}>
        <button
          ref={textRef}
          type="button"
          aria-describedby={id}
          onClick={() => setEdit({ opened: value, draft: value })}
          className={cn(
            BOX,
            "group cursor-text transition-colors outline-none hover:bg-surface-elevated focus-visible:ring-[3px] focus-visible:ring-ring/50",
            !value && "text-text-faint",
          )}
        >
          {value || placeholder}
          <span aria-hidden="true" className="relative">
            <Pencil className="absolute top-1/2 left-2 size-4 -translate-y-1/2 text-text-faint opacity-0 transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100 pointer-coarse:opacity-100" />
          </span>
        </button>
        <span id={id} hidden>
          Edit {label.toLowerCase()}
        </span>
      </span>
    );
  }

  return (
    <span className={WRAPPER}>
      <span className="relative grid w-fit max-w-full">
        {/* The box holds both texts: it grows with the new one, and never shrinks. */}
        <span aria-hidden="true" className={SIZER}>
          {edit.opened || placeholder}
        </span>
        <span aria-hidden="true" className={SIZER}>
          {edit.draft || placeholder}
          {"\u200b"}
        </span>
        <textarea
          ref={fieldRef}
          rows={1}
          aria-label={label}
          aria-invalid={refusal !== undefined}
          aria-describedby={refusal && id}
          aria-busy={isSaving}
          placeholder={placeholder}
          readOnly={isSaving}
          value={edit.draft}
          onChange={(event) => {
            setEdit({ ...edit, draft: event.target.value });
            setRefusal(undefined);
          }}
          onKeyDown={handleKeyDown}
          onBlur={() => void save()}
          className={cn(
            BOX,
            "absolute inset-0 size-full resize-none overflow-hidden bg-surface-elevated transition-opacity outline-none placeholder:text-text-faint focus:ring-[3px] focus:ring-ring/50 aria-busy:opacity-70 aria-invalid:ring-[3px] aria-invalid:ring-destructive/40",
          )}
        />
        {refusal && (
          // Over the page, so that it moves nothing.
          <span
            id={id}
            role="alert"
            className="absolute top-full left-0 z-10 mt-1.5 w-max max-w-[min(20rem,80vw)] rounded-md border bg-popover px-3 py-1.5 font-body text-sm font-normal tracking-normal text-destructive shadow-md"
          >
            {refusal}
          </span>
        )}
      </span>
    </span>
  );
}
