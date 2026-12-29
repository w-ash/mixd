/**
 * Shared workflow node configuration — icons, accent colors, labels.
 *
 * Used by both WorkflowGraph (full DAG) and PipelineStrip (compact inline view).
 */

import type { LucideIcon } from "lucide-react";
import {
  ArrowUpDown,
  Database,
  Filter,
  Merge,
  Send,
  Sparkles,
  Target,
} from "lucide-react";

import type { NodeType } from "#/api/generated/model";

export interface NodeCategoryConfig {
  Icon: LucideIcon;
  /** CSS color; its value follows the theme. */
  accentColor: string;
  label: string;
}

/**
 * One entry per node category. `satisfies Record<NodeType, …>` binds this to
 * the generated category union, so a category added server-side fails the
 * build here until it gets an icon, accent and label.
 */
const CATEGORY_CONFIG = {
  source: {
    Icon: Database,
    accentColor: "var(--color-node-source)",
    label: "Source",
  },
  enricher: {
    Icon: Sparkles,
    accentColor: "var(--color-node-enricher)",
    label: "Enricher",
  },
  filter: {
    Icon: Filter,
    accentColor: "var(--color-node-filter)",
    label: "Filter",
  },
  sorter: {
    Icon: ArrowUpDown,
    accentColor: "var(--color-node-sorter)",
    label: "Sorter",
  },
  selector: {
    Icon: Target,
    accentColor: "var(--color-node-selector)",
    label: "Selector",
  },
  combiner: {
    Icon: Merge,
    accentColor: "var(--color-node-combiner)",
    label: "Combiner",
  },
  destination: {
    Icon: Send,
    accentColor: "var(--color-node-destination)",
    label: "Destination",
  },
} satisfies Record<NodeType, NodeCategoryConfig>;

/** Category configs, indexable by any string (unknown categories yield undefined). */
export const NODE_CONFIG: Record<string, NodeCategoryConfig> = CATEGORY_CONFIG;

/**
 * Extract the category name from a dotted node type ("filter.by_metric" →
 * "filter"). Fallback for call sites with no loaded schema; prefer
 * `NodeSchemas.getCategory` where the API data is available.
 */
export function getNodeCategoryName(nodeType: string): string {
  return nodeType.split(".")[0];
}

/** Which connection handles a node exposes on the editor canvas. */
export interface NodeHandles {
  input: boolean;
  output: boolean;
}

/**
 * Handle visibility from the node type alone, for the window before the API
 * schemas load: a source takes no input, a destination produces no output,
 * everything else has both.
 */
export function fallbackNodeHandles(nodeType: string): NodeHandles {
  const category = getNodeCategoryName(nodeType);
  return { input: category !== "source", output: category !== "destination" };
}

/** Category config for a dotted node type, or null when the category is unknown. */
export function findNodeCategory(nodeType: string): NodeCategoryConfig | null {
  return NODE_CONFIG[getNodeCategoryName(nodeType)] ?? null;
}

/** Get category config for a dotted node type like "filter.by_metric". */
export function getNodeCategory(nodeType: string): NodeCategoryConfig {
  return findNodeCategory(nodeType) ?? NODE_CONFIG.source;
}

/**
 * Category config for a node, preferring the category the API declares over
 * the dotted node type. Pass `null` when no schema is loaded for the type.
 */
export function resolveNodeCategory(
  declared: NodeType | null,
  nodeType: string,
): NodeCategoryConfig {
  return (declared && NODE_CONFIG[declared]) ?? getNodeCategory(nodeType);
}

/**
 * Fit a whole pipeline in view, however long. The zoom stops at 100%, so a
 * workflow of one node does not fill the canvas. The padding is in pixels.
 */
export const FIT_VIEW = { padding: 24, minZoom: 0.1, maxZoom: 1 } as const;

/** Dots of a graph canvas, large enough to show when the graph is zoomed out. */
export const CANVAS_DOTS = { gap: 40, size: 2 } as const;

/** Color function for React Flow MiniMap nodes — maps category accent to a muted fill. */
export function miniMapNodeColor(node: { type?: string }) {
  const accent = NODE_CONFIG[node.type ?? ""]?.accentColor;
  return accent
    ? `color-mix(in srgb, ${accent} 60%, var(--color-surface-sunken))`
    : "var(--color-border)";
}

/** Format a dotted node type into a human-readable display name (e.g. "by_metric" → "by metric"). */
export function formatNodeTypeName(nodeType: string): string {
  return nodeType.split(".").pop()?.replace(/_/g, " ") ?? nodeType;
}

/** Lightweight track summary for playlist change evidence. */
export interface PlaylistChangeTrack {
  track_id: string;
  title: string;
  artists: string;
}

/**
 * What a destination node did to a playlist. A run from before mixd kept the
 * songs that didn't get there has no `missing` and `unanswered` keys.
 */
export interface PlaylistChanges {
  tracks_added: PlaylistChangeTrack[];
  tracks_removed: PlaylistChangeTrack[];
  tracks_added_total?: number;
  tracks_removed_total?: number;
  /** The service doesn't have them. */
  tracks_missing?: PlaylistChangeTrack[];
  tracks_missing_total?: number;
  /** The search for them on the service got no answer. */
  tracks_unanswered?: PlaylistChangeTrack[];
  tracks_unanswered_total?: number;
  tracks_moved: number;
  playlist_id: string;
  connector?: string | null;
  /** Opens the playlist at the service, for others too. */
  open_url?: string | null;
  /** Where the user finds a playlist without a link, in the service's words. */
  open_hint?: string | null;
}
