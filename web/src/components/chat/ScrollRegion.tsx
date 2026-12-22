import { type ReactNode, useEffect, useRef, useState } from "react";

/**
 * Wide content that scrolls inside its own frame. While it does, it is a named
 * region that the keyboard can reach and scroll.
 */
export function ScrollRegion({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [scrolls, setScrolls] = useState(false);

  useEffect(() => {
    const frame = ref.current;
    if (!frame?.firstElementChild) return;
    const sizes = new ResizeObserver(() =>
      setScrolls(frame.scrollWidth > frame.clientWidth),
    );
    sizes.observe(frame);
    sizes.observe(frame.firstElementChild);
    return () => sizes.disconnect();
  }, []);

  return (
    <div
      ref={ref}
      {...(scrolls && { role: "region", "aria-label": label, tabIndex: 0 })}
      className="overflow-x-auto rounded-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      {children}
    </div>
  );
}
