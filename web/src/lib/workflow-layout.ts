import {
  type Edge,
  getViewportForBounds,
  type Node,
  type Viewport,
  type XYPosition,
} from "@xyflow/react";
import type { ELK } from "elkjs/lib/elk-api";

import type { WorkflowTaskDefSchemaInput } from "#/api/generated/model";
import { FIT_VIEW, getNodeCategoryName } from "#/lib/workflow-config";

let elk: ELK | null = null;

async function getELK() {
  if (!elk) {
    const ELK = (await import("elkjs/lib/elk.bundled.js")).default;
    elk = new ELK();
  }
  return elk;
}

const DEFAULT_NODE_WIDTH = 240;
const DEFAULT_NODE_HEIGHT = 80;
const LAYER_GAP = 48;
const STAGGER_AMPLITUDE = 60;
/** Below this zoom, node labels are too small to read. */
const READABLE_ZOOM = 0.75;

const EDGE_STYLE = {
  animated: true,
  type: "smart" as const,
} as const;

export interface NodeDimension {
  width: number;
  height: number;
}

export function generateNodeId(type: string, existingIds: string[]): string {
  const base = type.replace(/\./g, "_");
  const existing = new Set(existingIds);
  let counter = 1;
  while (existing.has(`${base}_${counter}`)) counter++;
  return `${base}_${counter}`;
}

/**
 * Builds both React Flow edges and ELK edges in a single pass.
 * Validates upstream references against known task IDs to guard
 * against malformed workflow definitions.
 */
export function buildEdges(tasks: WorkflowTaskDefSchemaInput[]): {
  flowEdges: Edge[];
  elkEdges: { id: string; sources: string[]; targets: string[] }[];
} {
  const taskIds = new Set(tasks.map((t) => t.id));
  const flowEdges: Edge[] = [];
  const elkEdges: { id: string; sources: string[]; targets: string[] }[] = [];
  for (const task of tasks) {
    for (const upstream of task.upstream ?? []) {
      if (!taskIds.has(upstream)) continue;
      const id = `e-${upstream}-${task.id}`;
      flowEdges.push({ id, source: upstream, target: task.id, ...EDGE_STYLE });
      elkEdges.push({ id, sources: [upstream], targets: [task.id] });
    }
  }
  return { flowEdges, elkEdges };
}

/** The rendered size of each node that React Flow has measured. */
export function measuredSizes(
  nodes: readonly Node[],
): Map<string, NodeDimension> {
  const sizes = new Map<string, NodeDimension>();
  for (const { id, measured } of nodes) {
    if (measured?.width && measured.height) {
      sizes.set(id, { width: measured.width, height: measured.height });
    }
  }
  return sizes;
}

/** A node's box, at the default size until React Flow has measured it. */
function boxOf({ position, measured }: Pick<Node, "position" | "measured">) {
  return {
    ...position,
    width: measured?.width ?? DEFAULT_NODE_WIDTH,
    height: measured?.height ?? DEFAULT_NODE_HEIGHT,
  };
}

/**
 * The view an editor opens with: the whole graph when it is readable that way,
 * and otherwise its first node at the left edge, large enough to read.
 */
export function openingViewport(
  nodes: readonly Node[],
  canvas: NodeDimension,
): Viewport {
  const boxes = nodes.map(boxOf).toSorted((a, b) => a.x - b.x);
  const [first] = boxes;
  const top = Math.min(...boxes.map((box) => box.y));
  const fitted = getViewportForBounds(
    {
      x: first.x,
      y: top,
      width: Math.max(...boxes.map((box) => box.x + box.width)) - first.x,
      height: Math.max(...boxes.map((box) => box.y + box.height)) - top,
    },
    canvas.width,
    canvas.height,
    FIT_VIEW.minZoom,
    FIT_VIEW.maxZoom,
    FIT_VIEW.padding,
  );
  if (fitted.zoom >= READABLE_ZOOM) return fitted;
  return {
    x: FIT_VIEW.padding - first.x * READABLE_ZOOM,
    y: canvas.height / 2 - (first.y + first.height / 2) * READABLE_ZOOM,
    zoom: READABLE_ZOOM,
  };
}

/** Where a new node goes so that it follows the rightmost one. */
export function positionAfterLast(nodes: readonly Node[]): XYPosition {
  const last = nodes.toSorted((a, b) => b.position.x - a.position.x)[0];
  if (!last) return { x: 0, y: 0 };
  const { x, y, width } = boxOf(last);
  return { x: x + width + LAYER_GAP, y };
}

/**
 * The center of a new node at `position` when the canvas does not show all of
 * it, or null when it is already in view.
 */
export function centerIfHidden(
  position: XYPosition,
  view: Viewport,
  canvas: NodeDimension,
): XYPosition | null {
  const { x, y, width, height } = boxOf({ position });
  const left = x * view.zoom + view.x;
  const top = y * view.zoom + view.y;
  const isInView =
    left >= 0 &&
    top >= 0 &&
    left + width * view.zoom <= canvas.width &&
    top + height * view.zoom <= canvas.height;
  return isInView ? null : { x: x + width / 2, y: y + height / 2 };
}

/**
 * Creates invisible initial nodes for the measurement phase.
 *
 * All nodes are placed at (0, 0) with opacity 0 so React Flow can mount and
 * measure them via ResizeObserver without the user seeing unpositioned nodes.
 */
export function createInitialNodes(tasks: WorkflowTaskDefSchemaInput[]): {
  nodes: Node[];
  edges: Edge[];
} {
  const nodes: Node[] = tasks.map((task) => {
    const category = getNodeCategoryName(task.type);
    return {
      id: task.id,
      type: category,
      position: { x: 0, y: 0 },
      style: { opacity: 0 },
      data: {
        taskId: task.id,
        nodeType: task.type,
        config: task.config ?? {},
      },
    };
  });

  return { nodes, edges: buildEdges(tasks).flowEdges };
}

/**
 * Converts workflow tasks into React Flow nodes + edges with ELK auto-layout.
 *
 * Uses the "layered" algorithm flowing left-to-right. Each task becomes a node;
 * upstream references become edges. ELK computes x/y positions automatically.
 *
 * For linear chains (one node per layer), applies a gentle sine-wave stagger
 * to break up the flat horizontal line.
 *
 * When `nodeDimensions` is provided (from the measurement phase), each node
 * uses its actual rendered size for precise ELK spacing.
 */
export async function layoutWorkflow(
  tasks: WorkflowTaskDefSchemaInput[],
  nodeDimensions?: Map<string, NodeDimension>,
): Promise<{ nodes: Node[]; edges: Edge[] }> {
  if (tasks.length === 0) {
    return { nodes: [], edges: [] };
  }

  const children = tasks.map((task) => {
    const measured = nodeDimensions?.get(task.id);
    return {
      id: task.id,
      width: measured?.width ?? DEFAULT_NODE_WIDTH,
      height: measured?.height ?? DEFAULT_NODE_HEIGHT,
    };
  });

  const { flowEdges, elkEdges } = buildEdges(tasks);

  const elkInstance = await getELK();
  const graph = await elkInstance.layout({
    id: "root",
    layoutOptions: {
      "elk.algorithm": "layered",
      "elk.direction": "RIGHT",
      "elk.spacing.nodeNode": "80",
      "elk.layered.spacing.nodeNodeBetweenLayers": String(LAYER_GAP),
      "elk.spacing.edgeNode": "40",
      "elk.spacing.edgeEdge": "30",
      "elk.padding": "[left=50, top=50, right=50, bottom=50]",
      "elk.layered.nodePlacement.strategy": "NETWORK_SIMPLEX",
    },
    children,
    edges: elkEdges,
  });

  const taskMap = new Map(tasks.map((t) => [t.id, t]));
  const layoutChildren = graph.children ?? [];

  // Detect flat layouts: all nodes share the same Y coordinate
  const isFlat =
    layoutChildren.length > 1 &&
    layoutChildren.every((c) => c.y === layoutChildren[0].y);

  const flowNodes: Node[] = layoutChildren.map((child, i) => {
    const task = taskMap.get(child.id);
    const category = task ? getNodeCategoryName(task.type) : "source";
    const measured = nodeDimensions?.get(child.id);

    // Sine-wave stagger for flat linear chains
    const yOffset = isFlat
      ? Math.sin((i / (layoutChildren.length - 1)) * Math.PI) *
        STAGGER_AMPLITUDE
      : 0;

    return {
      id: child.id,
      type: category,
      position: { x: child.x ?? 0, y: (child.y ?? 0) + yOffset },
      // Without a size, React Flow measures the node itself.
      ...(measured && { measured }),
      data: {
        taskId: task?.id ?? child.id,
        nodeType: task?.type ?? "unknown",
        config: task?.config ?? {},
      },
    };
  });

  return { nodes: flowNodes, edges: flowEdges };
}
