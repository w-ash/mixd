import {
  defaultRangeExtractor,
  useWindowVirtualizer,
} from "@tanstack/react-virtual";
import {
  type ReactNode,
  useCallback,
  useLayoutEffect,
  useRef,
  useState,
} from "react";

import { TableBody } from "#/components/ui/table";

/**
 * Ask for the scroll position again when empty space comes on screen. The
 * browser can restore the position, after Back, without a scroll event.
 */
function resyncOnScreen(space: HTMLElement | null) {
  if (!space) return;
  const observer = new IntersectionObserver(([entry]) => {
    if (entry.isIntersecting) window.dispatchEvent(new Event("scroll"));
  });
  observer.observe(space);
  return () => observer.disconnect();
}

/** Rows rendered above and below the screen. */
const OVERSCAN = 20;

interface VirtualRowsProps {
  /** The id of each row, in order. */
  ids: string[];
  as: "tbody" | "ul";
  /** The usual height of a row in rem, for the rows not yet measured. */
  rowHeight: number;
  /** The row in use, which stays on the page when it scrolls off the screen. */
  keptId: string | null;
  /** The row puts `measureRef` and its `data-index` on its outer element. */
  renderRow: (
    index: number,
    measureRef: (row: HTMLElement | null) => void,
  ) => ReactNode;
}

/**
 * The body of a list that scrolls with the page. It renders the rows near the
 * screen, and empty space for the others.
 */
export function VirtualRows({
  ids,
  as,
  rowHeight,
  keptId,
  renderRow,
}: VirtualRowsProps) {
  const bodyRef = useRef<HTMLUListElement & HTMLTableSectionElement>(null);
  const [top, setTop] = useState(0);
  const [rem] = useState(() =>
    Number.parseFloat(getComputedStyle(document.documentElement).fontSize),
  );
  const keptIndex = keptId === null ? -1 : ids.indexOf(keptId);

  const virtualizer = useWindowVirtualizer({
    count: ids.length,
    getItemKey: useCallback((index: number) => ids[index], [ids]),
    estimateSize: () => rowHeight * rem,
    // Not rounded: the error would add up over the rows scrolled past.
    measureElement: (row) => row.getBoundingClientRect().height,
    overscan: OVERSCAN,
    // The rows on screen stay still when rows above them come or go.
    anchorTo: "end",
    // Read when the list mounts: the back button can scroll while it renders.
    initialOffset: undefined,
    scrollMargin: top,
    rangeExtractor: (range) => {
      const near = defaultRangeExtractor(range);
      return keptIndex < 0 || near.includes(keptIndex)
        ? near
        : [...near, keptIndex].sort((a, b) => a - b);
    },
  });

  // What is above the list can change height without rendering the list.
  useLayoutEffect(() => {
    if (!bodyRef.current) return;
    setTop(bodyRef.current.getBoundingClientRect().top + window.scrollY);
  });

  let end = top;
  const spaceTo = (start: number) => {
    const height = start - end;
    if (height < 1) return null;
    const key = `space-${end}`;
    return as === "ul" ? (
      <li key={key} ref={resyncOnScreen} inert style={{ height }} />
    ) : (
      <tr key={key} ref={resyncOnScreen} inert>
        <td style={{ height }} />
      </tr>
    );
  };
  // One flat array, so that a row keeps its element, and the focus, when it moves.
  const rows = virtualizer.getVirtualItems().flatMap((item) => {
    const space = spaceTo(item.start);
    end = item.end;
    return [space, renderRow(item.index, virtualizer.measureElement)];
  });
  const body = [rows, spaceTo(top + virtualizer.getTotalSize())];

  // The virtualizer holds the scroll position itself when a row changes height.
  return as === "ul" ? (
    <ul ref={bodyRef} className="[overflow-anchor:none]">
      {body}
    </ul>
  ) : (
    <TableBody ref={bodyRef} className="[overflow-anchor:none]">
      {body}
    </TableBody>
  );
}
