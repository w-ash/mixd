import {
  type Announcements,
  type ClientRect,
  closestCenter,
  DndContext,
  type DragEndEvent,
  type DragOverEvent,
  getClientRect,
  KeyboardSensor,
  PointerSensor,
  useSensor,
  useSensors,
} from "@dnd-kit/core";
import {
  SortableContext,
  sortableKeyboardCoordinates,
  verticalListSortingStrategy,
} from "@dnd-kit/sortable";
import {
  type KeyboardEvent,
  memo,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";

import type { PlaylistEntrySchema } from "#/api/generated/model";
import { BulkSelectionBar } from "#/components/shared/BulkSelectionBar";
import { ResponsiveTable } from "#/components/shared/ResponsiveTable";
import { Button } from "#/components/ui/button";
import { Checkbox } from "#/components/ui/checkbox";
import {
  Table,
  TableBody,
  TableHead,
  TableHeader,
  TableRow,
} from "#/components/ui/table";
import { useSelectionSet } from "#/hooks/useSelectionSet";
import {
  type MoveTarget,
  moveEntries,
  nameOf,
  placeOf,
  positionOf,
} from "#/lib/playlist-order";

import { MoveToPositionDialog } from "./MoveToPositionDialog";
import {
  LandingContext,
  PlaylistTrackCard,
  PlaylistTrackRow,
  SelectionSizeContext,
  type TrackRowActions,
} from "./PlaylistTrackRow";

// Constants, because the sensors must keep their identity: it reaches every row.
/** A short pull starts the drag, so a click on the grip only focuses it. */
const POINTER_OPTIONS = { activationConstraint: { distance: 5 } };
const KEYBOARD_OPTIONS = { coordinateGetter: sortableKeyboardCoordinates };

const SCREEN_READER_INSTRUCTIONS = {
  draggable:
    "To move this track one place, press Alt with the up or down arrow. " +
    "To carry it further, press Space, use the arrow keys, and press Space again. " +
    "Press Escape to cancel.",
};

interface PlaylistTrackEditorProps {
  entries: PlaylistEntrySchema[];
  /** Returns whether the order changed. */
  onMove: (ids: string[], target: MoveTarget) => boolean;
  onRemove: (ids: string[]) => void;
}

/**
 * The track list of a playlist: select tracks, and move them by drag, keyboard,
 * or menu. A move that starts on a selected row takes the whole selection.
 */
export const PlaylistTrackEditor = memo(function PlaylistTrackEditor({
  entries,
  onMove,
  onRemove,
}: PlaylistTrackEditorProps) {
  const ids = useMemo(() => entries.map((entry) => entry.id), [entries]);
  const selection = useSelectionSet(ids);
  const [draggedId, setDraggedId] = useState<string | null>(null);
  /** Where the dragged block would land, if it is over another place. */
  const [landing, setLanding] = useState<number | null>(null);
  const [positioningId, setPositioningId] = useState<string | null>(null);
  const listRef = useRef<HTMLElement>(null);
  const movedId = useRef<string | null>(null);

  const rowOf = (id: string) =>
    listRef.current?.querySelector<HTMLElement>(`[data-entry-id="${id}"]`);

  const blockOf = (id: string) =>
    selection.isSelected(id) ? [...selection.selected] : [id];

  function moveRow(id: string, target: MoveTarget) {
    if (onMove(blockOf(id), target)) movedId.current = id;
  }

  // The rows are memoized, so what they call must not change between renders.
  const latest = useRef({ moveRow, onRemove });
  latest.current = { moveRow, onRemove };
  const { toggle, clear } = selection;
  const actions = useMemo<TrackRowActions>(
    () => ({
      toggle,
      move: (id, to) => latest.current.moveRow(id, to),
      askPosition: setPositioningId,
      remove: (id) => {
        clear();
        latest.current.onRemove([id]);
      },
    }),
    [toggle, clear],
  );

  // The render that shows the move is the next one.
  useLayoutEffect(() => {
    if (!movedId.current) return;
    rowOf(movedId.current)?.scrollIntoView({ block: "nearest" });
    movedId.current = null;
  });

  const sensors = useSensors(
    useSensor(PointerSensor, POINTER_OPTIONS),
    useSensor(KeyboardSensor, KEYBOARD_OPTIONS),
  );

  /** Where a drop would put the dragged block, or null where it was. */
  const dropTarget = ({
    active,
    over,
  }: Pick<DragOverEvent, "active" | "over">) =>
    over && over.id !== active.id
      ? { from: String(active.id), onto: String(over.id) }
      : null;

  function handleDragOver(event: DragOverEvent) {
    const target = dropTarget(event);
    const block = blockOf(String(event.active.id));
    setLanding(target && positionOf(moveEntries(ids, block, target), block));
  }

  /**
   * dnd-kit measures the dragged row again when something enters or leaves the
   * page above it, such as a tooltip. Halfway through a scroll, it then loses the
   * distance scrolled. The row keeps the box that it had when the drag began.
   */
  const draggedBox = useRef<ClientRect | null>(null);
  const measuring = useMemo(
    () => ({
      draggable: {
        measure: (row: HTMLElement) => {
          draggedBox.current ??= getClientRect(row, { ignoreTransform: true });
          return draggedBox.current;
        },
      },
    }),
    [],
  );

  function endDrag() {
    draggedBox.current = null;
    setDraggedId(null);
    setLanding(null);
  }

  function handleDragEnd(event: DragEndEvent) {
    endDrag();
    const target = dropTarget(event);
    if (target) onMove(blockOf(target.from), target);
  }

  function handleKeyDown(event: KeyboardEvent) {
    const isStep = event.key === "ArrowUp" || event.key === "ArrowDown";
    if (!isStep || !event.altKey || draggedId) return;
    const row = (event.target as Element).closest<HTMLElement>(
      "[data-entry-id]",
    );
    if (!row?.dataset.entryId) return;
    event.preventDefault();
    moveRow(row.dataset.entryId, event.key === "ArrowUp" ? "up" : "down");
  }

  const place = (event: Pick<DragOverEvent, "active" | "over">) => {
    const block = blockOf(String(event.active.id));
    const target = dropTarget(event);
    return placeOf(
      entries,
      block,
      target ? moveEntries(ids, block, target) : ids,
    );
  };
  const announcements: Announcements = {
    onDragStart: ({ active }) => `Picked up ${place({ active, over: null })}.`,
    onDragOver: (event) => (event.over ? `${place(event)}.` : undefined),
    // A move announces its own result.
    onDragEnd: (event) =>
      dropTarget(event) ? undefined : `Not moved. ${place(event)}.`,
    onDragCancel: ({ active }) =>
      `Move cancelled. ${place({ active, over: null })}.`,
  };

  const isBlockDragged = draggedId !== null && selection.isSelected(draggedId);
  const rowProps = (entry: PlaylistEntrySchema) => {
    const selected = selection.isSelected(entry.id);
    return {
      entry,
      selected,
      isCarried: isBlockDragged && selected && entry.id !== draggedId,
      actions,
    };
  };

  const positioned = positioningId === null ? [] : blockOf(positioningId);

  return (
    <DndContext
      sensors={sensors}
      collisionDetection={closestCenter}
      measuring={measuring}
      onDragStart={({ active }) => setDraggedId(String(active.id))}
      onDragEnd={handleDragEnd}
      onDragCancel={endDrag}
      onDragOver={handleDragOver}
      accessibility={{
        announcements,
        screenReaderInstructions: SCREEN_READER_INSTRUCTIONS,
      }}
    >
      <section ref={listRef} aria-label="Tracks" onKeyDown={handleKeyDown}>
        <SelectionSizeContext value={selection.size}>
          <LandingContext value={landing}>
            <SortableContext items={ids} strategy={verticalListSortingStrategy}>
              <ResponsiveTable
                cards={
                  <div className="flex flex-col gap-2">
                    {entries.map((entry) => (
                      <PlaylistTrackCard key={entry.id} {...rowProps(entry)} />
                    ))}
                  </div>
                }
                table={
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead className="w-8">
                          <Checkbox
                            checked={selection.headerChecked}
                            onCheckedChange={selection.toggleAll}
                            aria-label="Select all tracks"
                          />
                        </TableHead>
                        <TableHead className="w-8" />
                        <TableHead className="text-right">#</TableHead>
                        <TableHead fit="flex" className="w-3/5">
                          Title
                        </TableHead>
                        <TableHead fit="flex" className="w-2/5">
                          Artists
                        </TableHead>
                        <TableHead fit="hide-second">Album</TableHead>
                        <TableHead className="text-right">Duration</TableHead>
                        <TableHead fit="hide-second" className="text-right">
                          Added
                        </TableHead>
                        <TableHead>
                          <span className="sr-only">Actions</span>
                        </TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {entries.map((entry) => (
                        <PlaylistTrackRow key={entry.id} {...rowProps(entry)} />
                      ))}
                    </TableBody>
                  </Table>
                }
              />
            </SortableContext>
          </LandingContext>
        </SelectionSizeContext>
      </section>

      {/* The drag listens on the page. The rows under it show no hover or tooltip. */}
      {draggedId && <div className="fixed inset-0 z-40 cursor-grabbing" />}

      {positioningId && (
        <MoveToPositionDialog
          what={nameOf(entries, positioned)}
          current={positionOf(ids, positioned)}
          last={ids.length - positioned.length + 1}
          onMove={(position) => moveRow(positioningId, { position })}
          onClose={() => setPositioningId(null)}
        />
      )}

      {/* Last, because it docks to the bottom of the page. */}
      <BulkSelectionBar count={selection.size} onClear={selection.clear}>
        <Button
          size="sm"
          variant="outline"
          onClick={() => {
            selection.clear();
            onRemove([...selection.selected]);
          }}
        >
          Remove selected
        </Button>
      </BulkSelectionBar>
    </DndContext>
  );
});
