import { useEffect, useRef } from "react";

interface ShortcutOptions {
  /** Listen only while true. */
  enabled?: boolean;
  /** Also fire while the focus is in a text field. */
  inFields?: boolean;
  /** Also fire while a dialog is open. */
  inDialogs?: boolean;
}

const TEXT_FIELD = [
  "textarea",
  "select",
  "[contenteditable]:not([contenteditable='false'])",
  "input:not([type='checkbox'], [type='radio'], [type='button'], [type='submit'], [type='reset'], [type='range'], [type='color'], [type='file'])",
].join();

/** A Radix dialog stays in the page, marked closed, while it animates out. */
const OPEN_DIALOG =
  ":is([role='dialog'], [role='alertdialog']):not([data-state='closed']), dialog[open]";

/** The layout decides whether one of these needs Shift, so Shift says nothing. */
const PUNCTUATION = /^[^\p{L}\p{N}\s]$/u;

/** True when the key and exactly the listed modifiers are down. */
function matches(event: KeyboardEvent, keys: readonly string[]): boolean {
  const isMac = navigator.userAgent.includes("Mac");
  const wants = (modifier: string) => keys.includes(modifier);
  const key = keys.find((k) => !["cmd", "shift", "alt"].includes(k));
  return (
    event.key.toLowerCase() === key?.toLowerCase() &&
    event.metaKey === (isMac && wants("cmd")) &&
    event.ctrlKey === (!isMac && wants("cmd")) &&
    (event.shiftKey === wants("shift") || PUNCTUATION.test(event.key)) &&
    event.altKey === wants("alt")
  );
}

/**
 * Run `callback` on a key combination, anywhere on the page.
 *
 * `keys` is one key plus modifiers, for example `["cmd", "k"]` or
 * `["alt", "ArrowUp"]`. `cmd` is Meta on a Mac and Ctrl elsewhere. An event that
 * another handler already prevented is left alone.
 */
export function useKeyboardShortcut(
  keys: readonly string[],
  callback: () => void,
  { enabled = true, inFields = false, inDialogs = false }: ShortcutOptions = {},
) {
  const latest = useRef({ keys, callback, inFields, inDialogs });
  latest.current = { keys, callback, inFields, inDialogs };

  useEffect(() => {
    if (!enabled) return;

    function handler(event: KeyboardEvent) {
      const { keys, callback, inFields, inDialogs } = latest.current;
      if (event.defaultPrevented || event.isComposing) return;
      if (!matches(event, keys)) return;
      if (!inFields && (event.target as Element).closest?.(TEXT_FIELD)) return;
      if (!inDialogs && document.querySelector(OPEN_DIALOG)) return;
      event.preventDefault();
      callback();
    }

    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [enabled]);
}
