/**
 * Orders of playlist entries, as lists of entry ids, and the words for them.
 *
 * A function that takes an order as it is now returns the new one. It returns
 * the same array when nothing changes, so a caller can skip the write.
 */
import type { PlaylistEntrySchema } from "#/api/generated/model";

import { tracksLabel } from "./format";

type Order = readonly string[];

/**
 * Where a block goes. `up` and `down` are one step. `position` counts from 1 and
 * is the place of the block's first entry. A drop puts the block where the
 * entry `onto` was, on its far side as seen from `from`, the dragged entry.
 */
export type MoveTarget =
  | "top"
  | "bottom"
  | "up"
  | "down"
  | { position: number }
  | { from: string; onto: string };

/** How many entries outside the block come before the place of `target`. */
function countBefore(
  order: Order,
  isMoved: (id: string) => boolean,
  target: MoveTarget,
): number {
  const othersIn = (part: Order) => part.filter((id) => !isMoved(id)).length;

  if (target === "top") return 0;
  if (target === "bottom") return order.length;
  if (target === "up")
    return othersIn(order.slice(0, order.findIndex(isMoved))) - 1;
  if (target === "down") {
    return othersIn(order.slice(0, order.findLastIndex(isMoved))) + 1;
  }
  if ("position" in target) return target.position - 1;
  const from = order.indexOf(target.from);
  const onto = order.indexOf(target.onto);
  return othersIn(order.slice(0, from < onto ? onto + 1 : onto));
}

function unlessSame(order: Order, next: Order): Order {
  const isSame =
    next.length === order.length && next.every((id, i) => id === order[i]);
  return isSame ? order : next;
}

/** Move the entries in `ids` as one block, in their current order. */
export function moveEntries(
  order: Order,
  ids: Iterable<string>,
  target: MoveTarget,
): Order {
  const moved = new Set(ids);
  const isMoved = (id: string) => moved.has(id);
  const block = order.filter(isMoved);
  if (block.length === 0) return order;

  const others = order.filter((id) => !isMoved(id));
  const at = Math.min(
    Math.max(countBefore(order, isMoved, target), 0),
    others.length,
  );
  return unlessSame(order, [
    ...others.slice(0, at),
    ...block,
    ...others.slice(at),
  ]);
}

/**
 * Put the entries in `ids` back where they were in `before`: each goes beside
 * its nearest old neighbour that is still in the list. The other entries keep
 * the order they have now, and an entry that is gone stays gone.
 */
export function putBack(
  order: Order,
  before: Order,
  ids: Iterable<string>,
): Order {
  const present = new Set(order);
  const returning = new Set(ids);
  const next = order.filter((id) => !returning.has(id));
  const placed = new Set(next);

  before.forEach((id, i) => {
    if (!returning.has(id) || !present.has(id)) return;
    let at = 0;
    for (let away = 1; away < before.length; away += 1) {
      const above = before[i - away];
      const below = before[i + away];
      if (placed.has(above)) at = next.indexOf(above) + 1;
      else if (placed.has(below)) at = next.indexOf(below);
      else continue;
      break;
    }
    next.splice(at, 0, id);
    placed.add(id);
  });
  return unlessSame(order, next);
}

/**
 * The order the user wants, for the entries that exist now. An entry that
 * `wanted` does not know stays beside its neighbour in `saved`.
 */
export function applyOrder(saved: Order, wanted: Order): Order {
  const exists = new Set(saved);
  const known = new Set(wanted);
  const unknown = saved.filter((id) => !known.has(id));
  const kept = wanted.filter((id) => exists.has(id));
  return unlessSame(saved, putBack([...kept, ...unknown], saved, unknown));
}

/** The place of a block's first entry, from 1. */
export function positionOf(order: Order, ids: Iterable<string>): number {
  const block = new Set(ids);
  return order.findIndex((id) => block.has(id)) + 1;
}

/** "Kelp", or "3 tracks". */
export function nameOf(entries: PlaylistEntrySchema[], ids: Order): string {
  const block = new Set(ids);
  return tracksLabel(
    entries.filter(({ id }) => block.has(id)).map(({ track }) => track),
  );
}

/** Which entries are where in `order`, for a screen reader. */
export function placeOf(
  entries: PlaylistEntrySchema[],
  ids: Order,
  order: Order,
): string {
  const from = ids.length === 1 ? "" : "from ";
  return `${nameOf(entries, ids)}, ${from}position ${positionOf(order, ids)} of ${order.length}`;
}
