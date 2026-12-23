import { replaceEqualDeep, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";

import { invalidateTags } from "#/api/cache-tags";
import { isNotFound } from "#/api/client";
import type { PlaylistEntrySchema } from "#/api/generated/model";
import {
  type getPlaylistTracksApiV1PlaylistsPlaylistIdTracksGetResponse as EntriesResponse,
  getGetPlaylistTracksApiV1PlaylistsPlaylistIdTracksGetQueryKey,
  useGetPlaylistTracksApiV1PlaylistsPlaylistIdTracksGet,
  useRemovePlaylistTracksApiV1PlaylistsPlaylistIdTracksDelete,
  useReorderPlaylistTracksApiV1PlaylistsPlaylistIdTracksReorderPatch,
} from "#/api/generated/playlists/playlists";
import { STALE } from "#/api/query-client";
import { useAnnounce } from "#/hooks/useAnnounce";
import { CannotUndoError, useUndoToast } from "#/hooks/useUndoToast";
import {
  applyOrder,
  type MoveTarget,
  moveEntries,
  nameOf,
  placeOf,
  putBack,
} from "#/lib/playlist-order";
import { toasts } from "#/lib/toasts";

/** What the user did that the saved list does not show yet. */
interface Edits {
  order: readonly string[] | null;
  /** Entries whose removal can still be undone, or is on its way. */
  removed: ReadonlySet<string>;
}

/** Steps on the same entries that come this close together are one move. */
const STEP_PAUSE_MS = 500;
const REMOVAL_UNDO_MS = 7000;

const NO_ENTRIES: PlaylistEntrySchema[] = [];
const NO_EDITS: Edits = { order: null, removed: new Set() };
/** Ends no offer, until there is one. */
const NO_OFFER = () => {};
const SILENT = { mutation: { meta: { suppressErrorToast: true } } };

const idsOf = (entries: PlaylistEntrySchema[]) =>
  entries.map((entry) => entry.id);

const entriesOf = (response: EntriesResponse | undefined) =>
  response?.status === 200 ? response.data.data : NO_ENTRIES;

/** The saved list with edits on top, and positions to match. */
function withEdits(saved: PlaylistEntrySchema[], { order, removed }: Edits) {
  const byId = new Map(saved.map((entry) => [entry.id, entry]));
  const savedIds = idsOf(saved);
  return (order ? applyOrder(savedIds, order) : savedIds)
    .filter((id) => !removed.has(id))
    .flatMap((id) => byId.get(id) ?? [])
    .map((entry, i) =>
      entry.position === i + 1 ? entry : { ...entry, position: i + 1 },
    );
}

function destination(target: MoveTarget): string {
  if (target === "top" || target === "bottom") return ` to the ${target}`;
  if (typeof target === "object" && "position" in target) {
    return ` to position ${target.position}`;
  }
  return "";
}

/**
 * The entries of a playlist as the user has arranged them, and the edits that
 * can be undone.
 *
 * An edit lies over the saved list until the server confirms it, so a refresh in
 * between does not hide it, and a refused edit needs only to be lifted off.
 * Writes go one at a time, each made from the saved list at the time it is sent.
 */
export function usePlaylistEntries(playlistId: string) {
  const queryClient = useQueryClient();
  const undoToast = useUndoToast();
  const announce = useAnnounce();
  const { mutateAsync: sendOrder } =
    useReorderPlaylistTracksApiV1PlaylistsPlaylistIdTracksReorderPatch(SILENT);
  const { mutateAsync: sendRemoval } =
    useRemovePlaylistTracksApiV1PlaylistsPlaylistIdTracksDelete(SILENT);

  const query = useGetPlaylistTracksApiV1PlaylistsPlaylistIdTracksGet(
    playlistId,
    undefined,
    { query: { staleTime: STALE.MEDIUM } },
  );
  const saved = entriesOf(query.data);

  const [edits, setEdits] = useState(NO_EDITS);
  const editsRef = useRef(edits);
  const lastWrite = useRef<Promise<void>>(Promise.resolve());
  const steps = useRef<{ ids: string[]; before: string[]; timer: number }>(
    null,
  );
  const endMoveOffer = useRef(NO_OFFER);
  const endRemovalOffer = useRef(NO_OFFER);

  const { move, remove, sendAll } = useMemo(() => {
    const tracksKey =
      getGetPlaylistTracksApiV1PlaylistsPlaylistIdTracksGetQueryKey(playlistId);
    const readSaved = () =>
      entriesOf(queryClient.getQueryData<EntriesResponse>(tracksKey));
    /** Make a confirmed edit part of the saved list. */
    const settle = (confirmed: Partial<Edits>) => {
      const entries = withEdits(readSaved(), { ...NO_EDITS, ...confirmed });
      queryClient.setQueryData<EntriesResponse>(tracksKey, (cached) =>
        cached?.status === 200
          ? { ...cached, data: { ...cached.data, data: entries } }
          : cached,
      );
    };
    const reload = () =>
      invalidateTags(queryClient, [`playlists:${playlistId}`]);

    const edit = (change: Partial<Edits>) => {
      editsRef.current = { ...editsRef.current, ...change };
      setEdits(editsRef.current);
    };
    const visible = () => withEdits(readSaved(), editsRef.current);
    const say = (ids: string[]) => {
      const entries = visible();
      announce(placeOf(entries, ids, idsOf(entries)));
    };

    const inTurn = (write: () => Promise<void>) => {
      const done = lastWrite.current.then(write);
      lastWrite.current = done.catch(() => {});
      return done;
    };

    /** Forget the steps being collected, and return where they started. */
    const takeSteps = () => {
      const taken = steps.current;
      if (taken) window.clearTimeout(taken.timer);
      steps.current = null;
      return taken;
    };

    /** Send the order on screen. A refusal drops every move not yet saved. */
    const saveOrder = () =>
      inTurn(async () => {
        const { order } = editsRef.current;
        if (!order) return;
        const savedIds = idsOf(readSaved());
        const next = applyOrder(savedIds, order);
        if (next !== savedIds) {
          try {
            await sendOrder({ playlistId, data: { entry_ids: [...next] } });
          } catch (error) {
            takeSteps();
            edit({ order: null });
            void reload();
            throw error;
          }
          settle({ order: next });
        }
        if (editsRef.current.order === order) edit({ order: null });
      });

    const reportUnsaved = (error: unknown) => {
      endMoveOffer.current();
      if (isNotFound(error)) {
        toasts.message("This playlist changed, so the move wasn't saved.", {
          description: "The list now shows the latest version.",
        });
      } else {
        toasts.message("Couldn't save the new order — order restored.");
      }
    };

    const sendSteps = () => {
      const taken = takeSteps();
      if (!taken) return;
      const now = idsOf(visible());
      // Steps that end where they started are no move.
      if (now.join() === taken.before.join()) endMoveOffer.current();
      say(taken.ids);
      saveOrder().catch(reportUnsaved);
    };

    const offerUndo = (ids: string[], before: string[], target: MoveTarget) => {
      const endOffer = undoToast.show({
        message: `Moved ${nameOf(visible(), ids)}${destination(target)}`,
        undo: async () => {
          takeSteps();
          const now = idsOf(visible());
          const nowSet = new Set(now);
          const present = ids.filter((id) => nowSet.has(id));
          if (present.length === 0) {
            throw new CannotUndoError(
              "The playlist no longer has what you moved.",
            );
          }
          edit({ order: putBack(now, before, present) });
          say(present);
          try {
            await saveOrder();
          } catch (error) {
            // The refusal also dropped a move made since.
            if (endMoveOffer.current !== endOffer) reportUnsaved(error);
            throw isNotFound(error)
              ? new CannotUndoError(
                  "This playlist changed. The list now shows the latest version.",
                )
              : error;
          }
        },
      });
      endMoveOffer.current = endOffer;
    };

    /** Move entries as one block, in their current order. False if none moves. */
    const move = (ids: string[], target: MoveTarget): boolean => {
      const isStep = target === "up" || target === "down";
      const before = idsOf(visible());
      const order = moveEntries(before, ids, target);
      if (order === before) {
        if (!steps.current) say(ids);
        return false;
      }

      const isNextStep = isStep && steps.current?.ids.join() === ids.join();
      if (!isNextStep) {
        sendSteps();
        offerUndo(ids, before, target);
      }
      edit({ order });

      if (isStep) {
        const start = takeSteps()?.before ?? before;
        const timer = window.setTimeout(sendSteps, STEP_PAUSE_MS);
        steps.current = { ids, before: start, timer };
      } else {
        say(ids);
        saveOrder().catch(reportUnsaved);
      }
      return true;
    };

    const showAgain = (ids: string[]) => {
      const removed = new Set(editsRef.current.removed);
      for (const id of ids) removed.delete(id);
      edit({ removed });
    };

    /** Delete what is left of `ids`: a 404 means that some are already gone. */
    const deleteEntries = async (ids: string[]): Promise<void> => {
      const saved = new Set(idsOf(readSaved()));
      const left = ids.filter((id) => saved.has(id));
      if (left.length === 0) return;
      try {
        await sendRemoval({ playlistId, data: { entry_ids: left } });
      } catch (error) {
        if (!isNotFound(error)) throw error;
        await reload();
        const now = new Set(idsOf(readSaved()));
        if (left.every((id) => now.has(id))) throw error;
        return deleteEntries(left);
      }
      settle({ removed: new Set(left) });
    };

    const saveRemoval = (ids: string[]) =>
      inTurn(async () => {
        try {
          await deleteEntries(ids);
        } catch {
          toasts.message("Couldn't remove — tracks restored.");
          void reload();
        }
        showAgain(ids);
      });

    /** Hide entries at once, and delete them when the Undo is over. */
    const remove = (ids: string[]) => {
      sendSteps();
      const what = nameOf(visible(), ids);
      edit({ removed: new Set([...editsRef.current.removed, ...ids]) });
      endRemovalOffer.current = undoToast.show({
        message: `Removed ${what}`,
        duration: REMOVAL_UNDO_MS,
        undo: async () => showAgain(ids),
        onExpire: () => void saveRemoval(ids),
      });
    };

    const sendAll = () => {
      sendSteps();
      endRemovalOffer.current();
    };

    return { move, remove, sendAll };
  }, [playlistId, queryClient, undoToast, announce, sendOrder, sendRemoval]);

  useEffect(() => sendAll, [sendAll]);

  const edited = useMemo(() => withEdits(saved, edits), [saved, edits]);
  // A save and the refresh after it repeat what is on screen. The same list then
  // keeps its identity, so that no row renders for them.
  const entriesRef = useRef(edited);
  entriesRef.current = replaceEqualDeep(entriesRef.current, edited);
  return { entries: entriesRef.current, query, move, remove };
}
