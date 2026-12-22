import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useState,
} from "react";
import { createPortal } from "react-dom";

type Announce = (message: string) => void;

const AnnounceContext = createContext<Announce | null>(null);

/** Long enough for a screen reader to reach the last of several messages. */
const CLEAR_AFTER_MS = 10_000;

/**
 * The app's polite live region.
 *
 * Each message is a node of its own, so a repeated message is new content and
 * messages sent together are all read.
 */
export function AnnounceProvider({ children }: { children: ReactNode }) {
  const [messages, setMessages] = useState<{ id: string; text: string }[]>([]);

  const announce = useCallback((text: string) => {
    const id = crypto.randomUUID();
    setMessages((current) => [...current, { id, text }]);
    setTimeout(
      () => setMessages((current) => current.filter((m) => m.id !== id)),
      CLEAR_AFTER_MS,
    );
  }, []);

  return (
    <AnnounceContext value={announce}>
      {children}
      {createPortal(
        <div aria-live="polite" className="sr-only">
          {messages.map(({ id, text }) => (
            <p key={id}>{text}</p>
          ))}
        </div>,
        document.body,
      )}
    </AnnounceContext>
  );
}

/** Returns a function that tells a screen reader what changed. */
export function useAnnounce(): Announce {
  const announce = useContext(AnnounceContext);
  if (!announce) {
    throw new Error("useAnnounce must be used within an AnnounceProvider");
  }
  return announce;
}
