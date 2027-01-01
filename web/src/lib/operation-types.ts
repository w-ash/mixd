/**
 * Single source of truth for how the operation types on the activity list read.
 *
 * One entry per type, and one per kind of sync, carries everything the UI needs: the display label for run
 * logs and the terminal-toast spec. The table is keyed on the full union, so a
 * new backend operation type is a compile error until every surface has copy
 * for it.
 */

import type { ListOperationRunsApiV1OperationRunsGetType } from "#/api/generated/model/listOperationRunsApiV1OperationRunsGetType";
import type { OperationRunSummarySchema } from "#/api/generated/model/operationRunSummarySchema";
import type { SyncKind } from "#/api/generated/model/syncKind";
import { getConnectorLabel } from "#/lib/connector-brand";

import { pluralize } from "./pluralize";

/** A group that the server filters activity by. It decides what is in each. */
export type OperationGroup =
  NonNullable<ListOperationRunsApiV1OperationRunsGetType>;

export const OPERATION_GROUP_LABELS: Record<OperationGroup, string> = {
  plays: "Listening history",
  likes: "Likes",
  playlists: "Playlists",
  artists: "Artists",
  workflows: "Workflows",
};

export function isOperationGroup(
  value: string | null,
): value is OperationGroup {
  return value !== null && Object.hasOwn(OPERATION_GROUP_LABELS, value);
}

/** Every type but the syncs, which `SYNC_KINDS` covers. */
export type RunOperationType =
  | "import_play_file"
  | "import_connector_playlists"
  | "sync_playlist_link"
  | "rebuild_play_history"
  | "artist_minting";

export interface OperationTypeSpec {
  /** Display name for run history rows and logs. */
  label: string;
  /**
   * REAL backend `summary_metrics` names emitted in a terminal event's `counts`
   * (from `OperationResult.to_counts()`). The first key that resolves to a
   * number feeds the title; none resolving means 0 → the bare "… complete"
   * phrasing.
   */
  countKeys: readonly string[];
  /** Terminal-toast title for the resolved count, and for the others if one
   * number can't tell what the run did. Null for a sync that changed nothing:
   * why it did not is for the caller to say. */
  title: (count: number, counts?: OperationCounts) => string | null;
}

export type OperationCounts = Record<string, unknown>;

/** "Rated 12 songs, tagged 1 song", with only the parts that happened, or null. */
function summarize(
  counts: OperationCounts,
  parts: Record<string, (count: number) => string>,
): string | null {
  const done = Object.entries(parts).flatMap(([key, say]) => {
    const count = counts[key];
    return typeof count === "number" && count > 0 ? [say(count)] : [];
  });
  if (done.length === 0) return null;
  const text = done.join(", ");
  return text[0].toUpperCase() + text.slice(1);
}

const PLAY_COUNT_KEYS = ["track_plays", "connector_plays", "raw_plays"];

export const OPERATION_TYPES: Record<RunOperationType, OperationTypeSpec> = {
  import_play_file: {
    label: "Play file import",
    countKeys: PLAY_COUNT_KEYS,
    title: (n) =>
      n > 0 ? `Imported ${pluralize(n, "play")}` : "Import complete",
  },
  import_connector_playlists: {
    label: "Playlist import",
    countKeys: ["succeeded", "imported"],
    title: (n) =>
      n > 0 ? `Imported ${pluralize(n, "playlist")}` : "Import complete",
  },
  artist_minting: {
    label: "Artist minting",
    countKeys: ["artists_created", "credits_linked", "tracks_processed"],
    title: (n) =>
      n > 0 ? `Minted ${pluralize(n, "artist")}` : "Minting complete",
  },
  sync_playlist_link: {
    label: "Playlist sync",
    countKeys: ["tracks_added"],
    title: (n) =>
      n > 0
        ? `Playlist synced, ${pluralize(n, "track")} added`
        : "Playlist synced",
  },
  rebuild_play_history: {
    label: "Play history rebuild",
    countKeys: ["groups_updated"],
    title: (n) =>
      n > 0 ? `Rebuilt ${pluralize(n, "play")}` : "Rebuild complete",
  },
};

/** A sync is recorded as `sync:<service>:<kind>`; its copy follows the kind. */
const SYNC_KINDS: Record<
  SyncKind,
  Omit<OperationTypeSpec, "label"> & { label: (service: string) => string }
> = {
  plays: {
    label: (service) => `${service} plays`,
    countKeys: PLAY_COUNT_KEYS,
    title: (n) => (n > 0 ? `Imported ${pluralize(n, "play")}` : null),
  },
  likes: {
    label: (service) => `${service} likes`,
    countKeys: ["imported", "already_liked", "candidates"],
    title: (n) => (n > 0 ? `Imported ${pluralize(n, "like")}` : null),
  },
  likes_export: {
    label: (service) => `Likes to ${service}`,
    countKeys: ["exported"],
    title: (_, counts = {}) =>
      summarize(counts, {
        exported: (n) => `sent ${pluralize(n, "like")}`,
        taken_back: (n) => `took back ${pluralize(n, "like")}`,
        not_taken_back: (n) => `couldn't take back ${pluralize(n, "like")}`,
      }),
  },
  playlist_rules: {
    label: (service) => `${service} playlist rules`,
    countKeys: ["preferences_applied"],
    title: (_, counts = {}) =>
      summarize(counts, {
        preferences_applied: (n) => `rated ${pluralize(n, "song")}`,
        tags_applied: (n) => `tagged ${pluralize(n, "song")}`,
        playlists_left: (n) =>
          `left ${pluralize(n, "playlist")} for the next run`,
      }),
  },
};

/** The copy for a wire-level `operation_type`, if this build knows the type. */
export function operationSpec(
  operationType: string,
): OperationTypeSpec | undefined {
  const [prefix, service, kind] = operationType.split(":");
  if (prefix === "sync" && service && kind && Object.hasOwn(SYNC_KINDS, kind)) {
    const spec = SYNC_KINDS[kind as SyncKind];
    return { ...spec, label: spec.label(getConnectorLabel(service)) };
  }
  return Object.hasOwn(OPERATION_TYPES, operationType)
    ? OPERATION_TYPES[operationType as RunOperationType]
    : undefined;
}

/**
 * Display label for a wire-level `operation_type`.
 *
 * `operation_type` is an unconstrained string on the API schema, so a run
 * written by a newer backend renders as a generic phrase rather than an
 * unreadable identifier.
 */
export function operationLabel(operationType: string): string {
  return operationSpec(operationType)?.label ?? "Operation";
}

/** Where a run shows: its own page for a workflow run, else its open row. */
export function runPath({
  id,
  workflow,
}: Pick<OperationRunSummarySchema, "id" | "workflow">): string {
  return workflow
    ? `/workflows/${workflow.workflow_id}/runs/${id}`
    : `/settings/activity?run=${id}`;
}
