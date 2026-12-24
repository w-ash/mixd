/**
 * Single source of truth for how the operation types on the activity list read.
 *
 * One entry per type carries everything the UI needs: the display label for run
 * logs and the terminal-toast spec. The table is keyed on the full union, so a
 * new backend operation type is a compile error until every surface has copy
 * for it.
 */

import type { ListOperationRunsApiV1OperationRunsGetType } from "#/api/generated/model/listOperationRunsApiV1OperationRunsGetType";
import type { OperationRunSummarySchema } from "#/api/generated/model/operationRunSummarySchema";
import type { SyncTargetSchemaId } from "#/api/generated/model/syncTargetSchemaId";

import { pluralize } from "./pluralize";

/** A group that the server filters activity by. It decides what is in each. */
export type OperationGroup =
  NonNullable<ListOperationRunsApiV1OperationRunsGetType>;

export const OPERATION_GROUP_LABELS: Record<OperationGroup, string> = {
  plays: "Listening history",
  likes: "Likes",
  playlists: "Playlists",
  enrichment: "Enrichment",
  workflows: "Workflows",
};

export function isOperationGroup(
  value: string | null,
): value is OperationGroup {
  return value !== null && Object.hasOwn(OPERATION_GROUP_LABELS, value);
}

export type RunOperationType =
  | "import_lastfm_history"
  | "import_spotify_likes"
  | "export_lastfm_likes"
  | "import_spotify_history"
  | "import_spotify_recent"
  | "import_apple_recent"
  | "import_connector_playlists"
  | "apply_assignments_bulk"
  | "sync_playlist_link"
  | "rebuild_play_history"
  | "album_enrichment"
  | "artist_enrichment"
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
  /** Terminal-toast title for the resolved count. */
  title: (count: number) => string;
}

export const OPERATION_TYPES: Record<RunOperationType, OperationTypeSpec> = {
  import_lastfm_history: {
    label: "Last.fm history import",
    countKeys: ["track_plays", "connector_plays", "raw_plays"],
    title: (n) =>
      n > 0 ? `Imported ${pluralize(n, "scrobble")}` : "Import complete",
  },
  import_spotify_likes: {
    label: "Spotify likes import",
    countKeys: ["imported", "already_liked", "candidates"],
    title: (n) =>
      n > 0 ? `Imported ${pluralize(n, "like")}` : "Import complete",
  },
  export_lastfm_likes: {
    label: "Last.fm likes export",
    countKeys: ["exported", "already_loved", "candidates"],
    title: (n) =>
      n > 0 ? `Exported ${pluralize(n, "love")}` : "Export complete",
  },
  import_spotify_history: {
    label: "Spotify history import",
    countKeys: ["track_plays", "connector_plays", "raw_plays"],
    title: (n) =>
      n > 0 ? `Imported ${pluralize(n, "scrobble")}` : "Import complete",
  },
  import_spotify_recent: {
    label: "Spotify recent plays import",
    countKeys: ["track_plays", "connector_plays", "raw_plays"],
    title: (n) =>
      n > 0 ? `Imported ${pluralize(n, "recent play")}` : "Already up to date",
  },
  import_apple_recent: {
    label: "Apple Music recent plays import",
    countKeys: ["track_plays", "connector_plays", "raw_plays"],
    title: (n) =>
      n > 0 ? `Imported ${pluralize(n, "recent play")}` : "Already up to date",
  },
  import_connector_playlists: {
    label: "Playlist import",
    countKeys: ["succeeded", "imported"],
    title: (n) =>
      n > 0 ? `Imported ${pluralize(n, "playlist")}` : "Import complete",
  },
  // Nothing starts one: only runs on record have this type.
  album_enrichment: {
    label: "Album enrichment",
    countKeys: ["resolved", "albums_processed"],
    title: (n) =>
      n > 0 ? `Identified ${pluralize(n, "album")}` : "Enrichment complete",
  },
  artist_enrichment: {
    label: "Artist enrichment",
    countKeys: ["resolved", "artists_processed"],
    title: (n) =>
      n > 0 ? `Identified ${pluralize(n, "artist")}` : "Enrichment complete",
  },
  artist_minting: {
    label: "Artist minting",
    countKeys: ["artists_created", "credits_linked", "tracks_processed"],
    title: (n) =>
      n > 0 ? `Minted ${pluralize(n, "artist")}` : "Minting complete",
  },
  apply_assignments_bulk: {
    label: "Apply all assignments",
    countKeys: ["updated", "assignments_processed"],
    title: (n) =>
      n > 0 ? `Applied ${pluralize(n, "assignment")}` : "Apply complete",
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

/** A scheduled run is recorded as `sync:<target>`. It does the work named here. */
const SYNC_TARGET_WORK: Record<SyncTargetSchemaId, RunOperationType> = {
  "apple:plays": "import_apple_recent",
  "lastfm:likes": "export_lastfm_likes",
  "lastfm:plays": "import_lastfm_history",
  "spotify:likes": "import_spotify_likes",
  "spotify:plays": "import_spotify_recent",
};

/** The copy for a wire-level `operation_type`, if this build knows the type. */
export function operationSpec(
  operationType: string,
): OperationTypeSpec | undefined {
  const target = operationType.replace(/^sync:/, "");
  const work = Object.hasOwn(SYNC_TARGET_WORK, target)
    ? SYNC_TARGET_WORK[target as SyncTargetSchemaId]
    : operationType;
  return Object.hasOwn(OPERATION_TYPES, work)
    ? OPERATION_TYPES[work as RunOperationType]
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
