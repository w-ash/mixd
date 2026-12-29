/**
 * Pure serializer: Library filter state → WorkflowDef.
 *
 * Powers the Library's "Save as Workflow" action. The tasks mirror the built-in
 * definitions in src/application/workflows/definitions/, so a saved filter reads
 * well in the workflow editor.
 *
 * A workflow starts from rated songs, because no source node gives the whole
 * library. Without a chosen rating these are Yah and Star, and the dialog says so.
 */

import type { WorkflowDefSchemaInput } from "#/api/generated/model/workflowDefSchemaInput";
import type { WorkflowTaskDefSchemaInput } from "#/api/generated/model/workflowTaskDefSchemaInput";
import type { PreferenceState } from "#/components/shared/PreferenceToggle";

export type TagMatchMode = "and" | "or";

export interface LibraryFilterState {
  /** Single preference state filter (multi-select is deferred; API is single-value). */
  preference?: PreferenceState | null;
  /** Tag values (already normalized by the UI). */
  tags?: string[];
  /** AND → match all tags, OR → match any. Defaults to AND. */
  tagMode?: TagMatchMode;
  /** Maximum tracks to include in the resulting playlist. */
  limit?: number;
}

export interface SerializerMeta {
  /** User-provided workflow name. */
  name: string;
  /** Optional description — defaults to a computed summary. */
  description?: string;
  /** The service on which each run makes its playlist. Without one, it stays in mixd. */
  service?: string;
}

/** How many songs a saved filter takes. The dialog says it. */
export const DEFAULT_LIMIT = 100;

/** The ratings of a song that the user wants to hear. */
const WANTED: PreferenceState[] = ["yah", "star"];

/**
 * Convert filter state + metadata into a WorkflowDef the API will accept.
 *
 * The slug is derived from the name — only lowercase alnum + underscores, so
 * it round-trips cleanly through JSON storage and URL paths.
 */
export function filtersToWorkflowDef(
  state: LibraryFilterState,
  meta: SerializerMeta,
): WorkflowDefSchemaInput {
  const id = toWorkflowId(meta.name);
  const tasks: WorkflowTaskDefSchemaInput[] = [];
  const limit = state.limit ?? DEFAULT_LIMIT;

  const tags = state.tags ?? [];

  // === Source ===
  let lastTaskId = "source";
  tasks.push({
    id: lastTaskId,
    type: "source.preferred_tracks",
    config: {
      states: state.preference ? [state.preference] : WANTED,
      sort_by: "rated_at_desc",
      // A limit before the tag filter would lose songs that have the tag.
      ...(tags.length === 0 && { limit }),
    },
  });

  // === Tag filter (requires enricher.tags upstream) ===
  if (tags.length > 0) {
    tasks.push({
      id: "enrich_tags",
      type: "enricher.tags",
      config: {},
      upstream: [lastTaskId],
    });
    tasks.push({
      id: "filter_tags",
      type: "filter.by_tag",
      config: {
        tags: tags.join(","),
        match_mode: state.tagMode === "or" ? "any" : "all",
      },
      upstream: ["enrich_tags"],
    });
    lastTaskId = "filter_tags";
  }

  // === Selector: always cap at limit ===
  tasks.push({
    id: "limit",
    type: "selector.limit_tracks",
    config: { count: limit, method: "first" },
    upstream: [lastTaskId],
  });

  // === Destination ===
  tasks.push({
    id: "create_playlist",
    type: "destination.create_playlist",
    config: {
      name: `${meta.name} {date}`,
      description:
        meta.description ?? summarizeFilters(state, "({track_count} tracks)"),
      ...(meta.service && { connector: meta.service }),
    },
    upstream: ["limit"],
  });

  return {
    id,
    name: meta.name,
    description: meta.description ?? summarizeFilters(state),
    version: "1.0",
    tasks,
  };
}

/** Human-readable one-liner describing the active filter state. */
export function summarizeFilters(
  state: LibraryFilterState,
  suffix?: string,
): string {
  const parts: string[] = [];
  if (state.preference) parts.push(`rating=${state.preference}`);
  if (state.tags && state.tags.length > 0) {
    const joiner = state.tagMode === "or" ? " OR " : " AND ";
    parts.push(`tags=${state.tags.join(joiner)}`);
  }

  const base =
    parts.length > 0 ? `Saved filter: ${parts.join(", ")}` : "Saved filter";
  return suffix ? `${base} ${suffix}` : base;
}

/** Derive a lowercase, alnum-underscore workflow ID from a display name. */
export function toWorkflowId(name: string): string {
  const slug = name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "");
  return slug || "saved_filter";
}
