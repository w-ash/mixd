import { useSortable } from "@dnd-kit/sortable";
import { CSS, useCombinedRefs } from "@dnd-kit/utilities";
import { GripVertical, MoreHorizontal, X } from "lucide-react";
import {
  createContext,
  memo,
  type ReactNode,
  useContext,
  useId,
  useMemo,
  useRef,
  useState,
} from "react";
import { Link } from "react-router";

import type { PlaylistEntrySchema } from "#/api/generated/model";
import { AlbumLink } from "#/components/shared/AlbumLink";
import { useBackLinkState } from "#/components/shared/BackLink";
import { GoToAlbumItem } from "#/components/shared/GoToAlbumItem";
import { TableCard } from "#/components/shared/TableCard";
import { TitleLink } from "#/components/shared/TitleLink";
import { UnresolvedTag } from "#/components/shared/UnresolvedTag";
import { Checkbox } from "#/components/ui/checkbox";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "#/components/ui/dropdown-menu";
import { IconButton } from "#/components/ui/icon-button";
import { TableCell, TableRow } from "#/components/ui/table";
import { formatArtists, formatDate, formatDuration } from "#/lib/format";
import { pluralize } from "#/lib/pluralize";
import { cn } from "#/lib/utils";

/** What the controls of a row do. Every row shares one stable object. */
export interface TrackRowActions {
  toggle: (id: string) => void;
  /** Move the row, or the whole selection when the row is part of it. */
  move: (id: string, to: "top" | "bottom") => void;
  askPosition: (id: string) => void;
  remove: (id: string) => void;
}

/**
 * How many tracks are selected. A context, and read only by an open menu and a
 * dragged row, so that a new count does not render every selected row.
 */
export const SelectionSizeContext = createContext(0);

/** Where the dragged block would land, read by the dragged row alone. */
export const LandingContext = createContext<number | null>(null);

const useBlockSize = (selected: boolean) => {
  const size = useContext(SelectionSizeContext);
  return selected ? size : 1;
};

interface TrackRowProps {
  entry: PlaylistEntrySchema;
  selected: boolean;
  /** Another row of the same selection is being dragged. */
  isCarried: boolean;
  actions: TrackRowActions;
  /** How many tracks the playlist has. */
  total: number;
  /** From `VirtualRows`, for the outer element. */
  measureRef: (row: HTMLElement | null) => void;
}

type Grip = Pick<
  ReturnType<typeof useSortable>,
  "attributes" | "listeners" | "setActivatorNodeRef"
>;

interface ContentProps
  extends Pick<TrackRowProps, "entry" | "selected" | "actions"> {
  grip: Grip;
  isDragging: boolean;
}

/** The controls take only what they use, so a new position renders none. */
interface ControlProps {
  id: string;
  title: string;
}

/**
 * Makes a row sortable. dnd-kit renders every row on each step of a drag, so a
 * row holds only this and passes the rest to memoized content.
 */
function useSortableRow({ entry, selected, isCarried }: TrackRowProps) {
  const {
    attributes,
    listeners,
    setNodeRef,
    setActivatorNodeRef,
    transform,
    transition,
    isDragging,
  } = useSortable({
    id: entry.id,
    // The default copies the whole list, once for each row.
    getNewIndex: ({ activeIndex, overIndex }) => {
      const index = entry.position - 1;
      if (index === activeIndex) return overIndex;
      if (activeIndex < index && index <= overIndex) return index - 1;
      if (overIndex <= index && index < activeIndex) return index + 1;
      return index;
    },
  });

  return {
    isDragging,
    grip: useMemo(
      () => ({ attributes, listeners, setActivatorNodeRef }),
      [attributes, listeners, setActivatorNodeRef],
    ),
    rowProps: {
      ref: setNodeRef,
      style: { transform: CSS.Transform.toString(transform), transition },
      "data-entry-id": entry.id,
      "data-state": selected ? "selected" : undefined,
      // It takes no input during the drag.
      inert: isCarried,
      className: cn(
        "scroll-my-32",
        isDragging &&
          "relative z-10 shadow-elevated outline-2 -outline-offset-2 outline-primary",
        isCarried && "opacity-50",
      ),
    },
  };
}

function Position({ entry, isDragging }: ContentProps) {
  return isDragging ? <LandingPosition entry={entry} /> : entry.position;
}

function LandingPosition({ entry }: Pick<ContentProps, "entry">) {
  return useContext(LandingContext) ?? entry.position;
}

function DraggedCount() {
  return (
    <span className="absolute bottom-full left-0 mb-1 rounded-full bg-primary px-2 py-0.5 font-display text-xs font-medium whitespace-nowrap text-primary-foreground">
      {pluralize(useBlockSize(true), "track")}
    </span>
  );
}

const SelectBox = memo(function SelectBox({
  id,
  title,
  selected,
  isDragging,
  onToggle,
}: ControlProps & {
  selected: boolean;
  isDragging: boolean;
  onToggle: TrackRowActions["toggle"];
}) {
  return (
    <span className="relative flex">
      <Checkbox
        checked={selected}
        onCheckedChange={() => onToggle(id)}
        aria-label={`Select ${title}`}
        className="mobile-tap-area"
      />
      {isDragging && selected && <DraggedCount />}
    </span>
  );
});

const GripButton = memo(function GripButton({
  title,
  grip,
}: {
  title: string;
  grip: Grip;
}) {
  return (
    <IconButton
      ref={grip.setActivatorNodeRef}
      label={`Reorder ${title}`}
      tooltip="Drag, or press Alt+↑ or Alt+↓"
      tooltipSide="left"
      className="cursor-grab touch-none text-text-faint hover:text-text"
      {...grip.attributes}
      {...grip.listeners}
    >
      <GripVertical />
    </IconButton>
  );
});

function MoveItems({
  id,
  selected,
  actions,
}: {
  id: string;
  selected: boolean;
  actions: TrackRowActions;
}) {
  const count = useBlockSize(selected);
  const what = count > 1 ? `${pluralize(count, "track")} ` : "";
  return (
    <>
      <DropdownMenuItem onSelect={() => actions.move(id, "top")}>
        Move {what}to top
      </DropdownMenuItem>
      <DropdownMenuItem onSelect={() => actions.move(id, "bottom")}>
        Move {what}to bottom
      </DropdownMenuItem>
      <DropdownMenuItem onSelect={() => actions.askPosition(id)}>
        Move {what}to position…
      </DropdownMenuItem>
    </>
  );
}

/**
 * The row's menu. Every mounted Radix menu listens to each key press on the
 * page, so a row mounts its own when the button is first reached.
 */
const RowMenu = memo(function RowMenu({
  id,
  title,
  albumId,
  selected,
  actions,
}: ControlProps & {
  albumId: string | null | undefined;
  selected: boolean;
  actions: TrackRowActions;
}) {
  const [isMounted, setIsMounted] = useState(false);
  const [isOpen, setIsOpen] = useState(false);
  const buttonId = useId();
  const buttonRef = useRef<HTMLButtonElement>(null);
  const mount = () => setIsMounted(true);

  return (
    <span className="relative flex">
      <IconButton
        ref={buttonRef}
        id={buttonId}
        label={`More actions for ${title}`}
        tooltipSide="left"
        className="text-text-muted hover:text-text"
        aria-haspopup="menu"
        aria-expanded={isOpen}
        onPointerEnter={mount}
        onFocus={mount}
        onClick={() => {
          mount();
          setIsOpen(!isOpen);
        }}
      >
        <MoreHorizontal />
      </IconButton>
      {isMounted && (
        <DropdownMenu open={isOpen} onOpenChange={setIsOpen}>
          <DropdownMenuTrigger asChild>
            <span
              aria-hidden="true"
              className="pointer-events-none absolute inset-0"
            />
          </DropdownMenuTrigger>
          <DropdownMenuContent
            align="end"
            aria-labelledby={buttonId}
            onPointerDownOutside={(event) => {
              // The button closes the menu itself.
              if (buttonRef.current?.contains(event.target as Node)) {
                event.preventDefault();
              }
            }}
          >
            <MoveItems id={id} selected={selected} actions={actions} />
            <GoToAlbumItem albumId={albumId} />
          </DropdownMenuContent>
        </DropdownMenu>
      )}
    </span>
  );
});

const RemoveButton = memo(function RemoveButton({
  id,
  title,
  onRemove,
}: ControlProps & { onRemove: TrackRowActions["remove"] }) {
  return (
    <IconButton
      label={`Remove ${title}`}
      tooltipSide="left"
      className="text-text-muted hover:text-destructive"
      onClick={() => onRemove(id)}
    >
      <X />
    </IconButton>
  );
});

/** The four controls of a track, for a row and a card to lay out. */
function controlsOf({
  entry,
  selected,
  actions,
  grip,
  isDragging,
}: ContentProps) {
  const control = { id: entry.id, title: entry.track.title };
  return {
    select: (
      <SelectBox
        {...control}
        selected={selected}
        isDragging={isDragging}
        onToggle={actions.toggle}
      />
    ),
    reorder: <GripButton title={control.title} grip={grip} />,
    menu: (
      <RowMenu
        {...control}
        albumId={entry.track.album_id}
        selected={selected}
        actions={actions}
      />
    ),
    remove: <RemoveButton {...control} onRemove={actions.remove} />,
  };
}

/** `children`, the link to the track, or the title of an entry that has none. */
function EntryTitle({
  entry,
  children,
}: Pick<TrackRowProps, "entry"> & { children: ReactNode }) {
  if (entry.is_resolved !== false) return children;
  return (
    <span className="flex min-w-0 items-center gap-2 text-text">
      <span className="truncate">{entry.track.title}</span>
      <UnresolvedTag />
    </span>
  );
}

const RowCells = memo(function RowCells(props: ContentProps) {
  const { entry } = props;
  const { track } = entry;
  const artists = formatArtists(track.artists);
  const { select, reorder, menu, remove } = controlsOf(props);
  const backLinkState = useBackLinkState();
  return (
    <>
      <TableCell className="w-8">{select}</TableCell>
      <TableCell className="w-8 px-0 py-1.5">{reorder}</TableCell>
      <TableCell className="text-right tabular-nums text-text-muted">
        <Position {...props} />
      </TableCell>
      <TableCell
        fit="flex"
        className="w-3/5 font-medium text-text"
        title={track.title}
      >
        <EntryTitle entry={entry}>
          <Link
            to={`/library/${track.id}`}
            state={backLinkState}
            className="transition-colors hover:text-primary"
          >
            {track.title}
          </Link>
        </EntryTitle>
      </TableCell>
      <TableCell fit="flex" className="w-2/5 text-text-muted" title={artists}>
        {artists}
      </TableCell>
      <TableCell
        fit="hide-second"
        className="max-w-40 truncate text-text-muted"
        title={track.album ?? undefined}
      >
        {track.album ? <AlbumLink track={track} /> : "—"}
      </TableCell>
      <TableCell className="text-right tabular-nums text-text-muted">
        {formatDuration(track.duration_ms)}
      </TableCell>
      <TableCell fit="hide-second" className="text-right text-text-muted">
        {formatDate(entry.added_at)}
      </TableCell>
      <TableCell className="py-1.5">
        <div className="flex items-center justify-end gap-1 pointer-coarse:gap-3">
          {menu}
          {remove}
        </div>
      </TableCell>
    </>
  );
});

/** One track of the playlist as a table row. */
export const PlaylistTrackRow = memo(function PlaylistTrackRow(
  props: TrackRowProps,
) {
  const { entry, selected, actions, measureRef } = props;
  const { rowProps, ...drag } = useSortableRow(props);
  const ref = useCombinedRefs(rowProps.ref, measureRef);
  return (
    <TableRow
      {...rowProps}
      ref={ref}
      data-index={entry.position - 1}
      // The header is the first row.
      aria-rowindex={entry.position + 1}
      className={cn(
        rowProps.className,
        drag.isDragging && "bg-surface-elevated",
      )}
    >
      <RowCells {...drag} entry={entry} selected={selected} actions={actions} />
    </TableRow>
  );
});

/**
 * Two controls, one above the other: the first is level with the title, and
 * their centers are 44px apart, so each has a full touch target.
 */
const CARD_CONTROLS = "-my-1.5 flex flex-col gap-3";

const CardContent = memo(function CardContent(props: ContentProps) {
  const { entry } = props;
  const { track } = entry;
  const artists = formatArtists(track.artists);
  const { select, reorder, menu, remove } = controlsOf(props);
  const backLinkState = useBackLinkState();
  return (
    <TableCard
      className={props.isDragging ? "bg-surface-elevated" : undefined}
      leading={
        <div className={CARD_CONTROLS}>
          <span className="flex size-8 items-center justify-center">
            {select}
          </span>
          {reorder}
        </div>
      }
      trailing={
        <div className={CARD_CONTROLS}>
          {menu}
          {remove}
        </div>
      }
    >
      <div className="font-display text-sm font-medium">
        <EntryTitle entry={entry}>
          <TitleLink to={`/library/${track.id}`} state={backLinkState}>
            {track.title}
          </TitleLink>
        </EntryTitle>
      </div>
      <p className="truncate text-sm text-text-muted">
        {artists}
        {artists && track.album && " · "}
        <AlbumLink track={track} />
      </p>
      <div className="mt-1.5 flex items-center gap-3 text-xs whitespace-nowrap tabular-nums text-text-muted">
        <span>
          #<Position {...props} />
        </span>
        <span>{formatDuration(track.duration_ms)}</span>
        {entry.added_at && <span>Added {formatDate(entry.added_at)}</span>}
      </div>
    </TableCard>
  );
});

/** One track of the playlist as a card, for narrow screens. */
export const PlaylistTrackCard = memo(function PlaylistTrackCard(
  props: TrackRowProps,
) {
  const { entry, selected, actions, total, measureRef } = props;
  const { rowProps, ...drag } = useSortableRow(props);
  return (
    <li
      ref={measureRef}
      data-index={entry.position - 1}
      aria-posinset={entry.position}
      aria-setsize={total}
      className="pb-2 last:pb-0"
    >
      <div
        {...rowProps}
        className={cn(rowProps.className, "rounded-md outline-offset-0")}
      >
        <CardContent
          {...drag}
          entry={entry}
          selected={selected}
          actions={actions}
        />
      </div>
    </li>
  );
});
