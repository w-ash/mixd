import {
  createContext,
  type MouseEvent,
  type ReactNode,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useLocation } from "react-router";

import { useKeyboardShortcut } from "#/hooks/useKeyboardShortcut";
import { toasts } from "#/lib/toasts";

const UNDO_MS = 20_000;

/**
 * Throw from `undo` when the change can't be taken back. The message is shown
 * to the user, with no offer to try again.
 */
export class CannotUndoError extends Error {}

interface UndoOptions {
  /** What just happened, for example "Moved 3 tracks to the top". */
  message: string;
  description?: string;
  /** Takes the change back. A rejection offers Try again. */
  undo: () => Promise<unknown>;
  /** What the undo couldn't bring back, shown under "Undone". */
  undoneDescription?: string;
  /** How long the offer stands. The default is 20 seconds. */
  duration?: number;
  /**
   * Runs once if the offer ends and the change stands: the time ran out, the
   * user closed it or left the page, or a newer offer replaced it.
   */
  onExpire?: () => void;
}

interface UndoToast {
  /**
   * Offer to undo the change just made. Replaces the offer before it.
   *
   * Returns a function that ends this offer and no other, and runs `onExpire` if
   * it has not run. A component that holds a write back until `onExpire` calls it
   * when it unmounts, or before a write that depends on the held one.
   */
  show: (options: UndoOptions) => () => void;
}

interface Offer extends UndoOptions {
  id: string;
  pathname: string;
  /** False while the undo runs, and once the offer has ended. */
  isPending: boolean;
}

const UndoToastContext = createContext<UndoToast | null>(null);

/**
 * Holds the one Undo that is open, and runs it on Cmd/Ctrl+Z.
 *
 * It lives above the pages, so an Undo works after the row that offered it is
 * gone, and closes when the page changes.
 */
export function UndoToastProvider({ children }: { children: ReactNode }) {
  const { pathname } = useLocation();
  const pathnameRef = useRef(pathname);
  pathnameRef.current = pathname;
  const currentRef = useRef<Offer | null>(null);
  const [isOffered, setIsOffered] = useState(false);

  const { toast, undoCurrent, leave } = useMemo(() => {
    const setCurrent = (offer: Offer | null) => {
      currentRef.current = offer;
      setIsOffered(offer !== null);
    };

    // An undo that is already running decides the outcome itself.
    const close = (offer: Offer) => {
      if (currentRef.current === offer) setCurrent(null);
      if (!offer.isPending) return;
      offer.isPending = false;
      offer.onExpire?.();
    };

    const run = async (offer: Offer) => {
      if (!offer.isPending) return;
      offer.isPending = false;
      // Keeping the button in place keeps the keyboard focus on it.
      toasts.loading("Undoing…", {
        id: offer.id,
        description: undefined,
        duration: Number.POSITIVE_INFINITY,
        action: { label: "Undo", onClick: (event) => event.preventDefault() },
        actionButtonStyle: { opacity: 0.5 },
      });
      try {
        await offer.undo();
      } catch (error) {
        offer.isPending = true;
        const isOpen = currentRef.current === offer;
        const isFinal = error instanceof CannotUndoError;
        if (isOpen && !isFinal) {
          toasts.error("Couldn't undo", error, {
            ...toastOptions(offer),
            action: undoAction("Try again", offer),
          });
          return;
        }
        close(offer);
        toasts.error("Couldn't undo", error, {
          ...(isFinal && { description: error.message }),
          ...(isOpen && { id: offer.id }),
          duration: undefined,
          action: undefined,
        });
        return;
      }
      if (currentRef.current !== offer) return;
      setCurrent(null);
      toasts.success("Undone", {
        id: offer.id,
        description: offer.undoneDescription,
        duration: undefined,
        action: undefined,
      });
    };

    const undoAction = (label: string, offer: Offer) => ({
      label,
      onClick: (event: MouseEvent) => {
        // The same toast goes on to show the result.
        event.preventDefault();
        void run(offer);
      },
    });

    const toastOptions = (offer: Offer) => ({
      id: offer.id,
      duration: offer.duration ?? UNDO_MS,
      actionButtonStyle: undefined,
      onAutoClose: () => close(offer),
      onDismiss: () => close(offer),
    });

    const end = (offer: Offer | null) => {
      if (!offer || currentRef.current !== offer) return;
      toasts.dismiss(offer.id);
      close(offer);
    };

    const show = (options: UndoOptions) => {
      end(currentRef.current);
      const offer: Offer = {
        ...options,
        id: crypto.randomUUID(),
        pathname: pathnameRef.current,
        isPending: true,
      };
      setCurrent(offer);
      toasts.success(offer.message, {
        ...toastOptions(offer),
        description: offer.description,
        action: undoAction("Undo", offer),
      });
      return () => end(offer);
    };

    const undoCurrent = () => {
      if (currentRef.current) void run(currentRef.current);
    };

    /** Close an offer made on another page. */
    const leave = (pathname: string) => {
      if (currentRef.current?.pathname !== pathname) end(currentRef.current);
    };

    return { toast: { show }, undoCurrent, leave };
  }, []);

  useEffect(() => leave(pathname), [pathname, leave]);

  useKeyboardShortcut(["cmd", "z"], undoCurrent, {
    enabled: isOffered,
    // A dialog can make the offer itself, as the import picker does.
    inDialogs: true,
  });

  return <UndoToastContext value={toast}>{children}</UndoToastContext>;
}

/**
 * Offer an Undo for a change, one at a time for the whole app.
 *
 * An offer belongs to the page it is made on, so `show` in the same handler as
 * `navigate` expires at once: call it from the page navigated to. `onExpire` does
 * not run when the whole app unmounts, for example when the tab closes.
 */
export function useUndoToast(): UndoToast {
  const context = useContext(UndoToastContext);
  if (!context) {
    throw new Error("useUndoToast must be used within an UndoToastProvider");
  }
  return context;
}
