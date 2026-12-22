import { useEffect, useRef, useState } from "react";
import { useLocation } from "react-router";

const DELAY_MS = 200;

/**
 * Text of a box that types ahead of the value it controls.
 *
 * `type` shows the text at once and passes it to `onChange` when the user
 * pauses; an empty text goes at once. `flush` passes waiting text now. A value
 * that comes from elsewhere, such as Back, replaces the text.
 */
export function useDelayedText(
  value: string,
  onChange: (next: string) => void,
) {
  const [text, setText] = useState(value);
  const latest = useRef({ value, onChange });
  latest.current = { value, onChange };
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  // What `onChange` got and `value` does not show yet. The router updates in a
  // transition, so the user can type more before an older text comes back.
  const sent = useRef<string[]>([]);

  const send = (next: string) => {
    clearTimeout(timer.current);
    if (next === (sent.current.at(-1) ?? latest.current.value)) return;
    sent.current.push(next);
    latest.current.onChange(next);
  };

  // Every navigation, because a link can overtake a text that was sent, and then
  // `value` does not change.
  const location = useLocation();
  const shown = useRef({ value, location });
  useEffect(() => {
    const isNewValue = value !== shown.current.value;
    const isNavigation = location !== shown.current.location;
    shown.current = { value, location };
    const own = sent.current.lastIndexOf(value);
    if (own >= 0) {
      sent.current.splice(0, own + 1);
    } else if (isNewValue || (isNavigation && sent.current.length > 0)) {
      sent.current = [];
      clearTimeout(timer.current);
      setText(value);
    }
  }, [value, location]);

  useEffect(() => () => clearTimeout(timer.current), []);

  return {
    text,
    type: (next: string) => {
      setText(next);
      if (next === "") return send(next);
      clearTimeout(timer.current);
      timer.current = setTimeout(() => send(next), DELAY_MS);
    },
    flush: () => send(text),
  };
}
