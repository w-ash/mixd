import { useCallback, useEffect, useRef } from "react";
import { Toaster as Sonner, type ToasterProps, useSonner } from "sonner";

import { useTheme } from "#/contexts/ThemeContext";
import { useIsMobile } from "#/hooks/useIsMobile";

/**
 * Sonner holds the countdowns only while the pointer is on the list. These two do
 * the same for the keyboard, by moving that "hovered" state with the focus.
 */
function hold(list: Element | null | undefined) {
  list?.dispatchEvent(new MouseEvent("mousemove", { bubbles: true }));
}
function release(list: Element | null | undefined) {
  list?.dispatchEvent(
    new MouseEvent("mouseout", { bubbles: true, relatedTarget: document.body }),
  );
}

/**
 * Follows the focus in and out of the toast list. A changing toast needs a look
 * of its own: Sonner then drops the hold, and a focused button that is removed
 * sends no blur.
 */
function useHoldOnFocus() {
  const ref = useRef<HTMLDivElement>(null);
  const isHeld = useRef(false);
  const { toasts } = useSonner();

  const follow = useCallback((focused: Element | null) => {
    const list = ref.current?.querySelector("[data-sonner-toaster]");
    const isInside = list?.contains(focused) ?? false;
    if (isInside) hold(list);
    else if (isHeld.current) release(list);
    isHeld.current = isInside;
  }, []);

  useEffect(() => follow(document.activeElement), [toasts, follow]);

  return {
    ref,
    onFocus: (event: React.FocusEvent) => follow(event.target),
    onBlur: (event: React.FocusEvent) => follow(event.relatedTarget),
  };
}

/** The app's focus ring. Sonner's own is black, and its selectors are stronger. */
const FOCUS_RING = "focus-visible:ring-[3px]! focus-visible:ring-ring/50!";

/** Clears the mobile header, which is 3.5rem tall. */
const BELOW_HEADER = { top: "calc(4rem + env(safe-area-inset-top))" };

/** Clears the player that is docked at the bottom, by Sonner's own distance. */
const ABOVE_PLAYER = { bottom: "calc(24px + var(--now-playing-height))" };

/**
 * Global toast renderer. Mounted once at the app root.
 *
 * Defaults tuned for mixd's dark editorial aesthetic:
 *   - desktop: bottom-right, out of the way of the sidebar + main content
 *   - mobile: top-center, so toasts sit above the bottom nav and remain
 *     tappable for deep-link actions
 *   - richColors: success/error/info/warning get semantic tinting
 *   - closeButton: long-duration toasts must be dismissible
 *   - expand: stack vertically so multi-operation flows stay legible
 *   - duration: 5s — long enough to read, short enough not to nag
 */
export function Toaster(props: ToasterProps) {
  const { resolvedTheme } = useTheme();
  const isMobile = useIsMobile();
  const holdOnFocus = useHoldOnFocus();
  return (
    <div className="contents" {...holdOnFocus}>
      <Sonner
        theme={resolvedTheme}
        className="toaster group"
        position={isMobile ? "top-center" : "bottom-right"}
        offset={isMobile ? BELOW_HEADER : ABOVE_PLAYER}
        mobileOffset={BELOW_HEADER}
        richColors
        closeButton
        expand
        duration={5000}
        toastOptions={{
          classNames: {
            title: "font-display text-sm",
            description: "font-body text-popover-foreground/75!",
            actionButton: `mobile-tap-area font-display ${FOCUS_RING}`,
            closeButton: `mobile-tap-area ${FOCUS_RING}`,
          },
        }}
        style={
          {
            // A modal dialog turns pointer events off for all that is outside it.
            pointerEvents: "auto",
            "--normal-bg": "var(--popover)",
            "--normal-text": "var(--popover-foreground)",
            "--normal-border": "var(--border)",
            "--border-radius": "var(--radius)",
            // Sonner's own green is 4.25:1 on its light background.
            ...(resolvedTheme === "light" && {
              "--success-text": "hsl(140, 100%, 24%)",
            }),
          } as React.CSSProperties
        }
        {...props}
      />
    </div>
  );
}
