import type { Node } from "@xyflow/react";
import { describe, expect, it } from "vitest";

import { centerIfHidden, openingViewport } from "./workflow-layout";

const box = (x: number, y = 0, width = 200): Node => ({
  id: `n${x}`,
  position: { x, y },
  measured: { width, height: 80 },
  data: {},
});

const CANVAS = { width: 800, height: 600 };

/** Where a node's box lands on the canvas. */
function onCanvas(
  { position, measured }: Node,
  view: { x: number; y: number; zoom: number },
) {
  return {
    left: position.x * view.zoom + view.x,
    right: (position.x + (measured?.width ?? 0)) * view.zoom + view.x,
    middle: (position.y + (measured?.height ?? 0) / 2) * view.zoom + view.y,
  };
}

describe("openingViewport", () => {
  it("shows a whole graph that is readable, no larger than life and centred", () => {
    const nodes = [box(100), box(500)];

    const view = openingViewport(nodes, CANVAS);

    expect(view.zoom).toBe(1);
    const { left } = onCanvas(nodes[0], view);
    const { right } = onCanvas(nodes[1], view);
    expect(left).toBeCloseTo(CANVAS.width - right);
  });

  it("starts a long graph at its first step, large enough to read", () => {
    const nodes = [box(1500), box(50, 30), box(3000)];

    const view = openingViewport(nodes, CANVAS);

    expect(view.zoom).toBe(0.75);
    const first = onCanvas(nodes[1], view);
    expect(first.left).toBe(24);
    expect(first.middle).toBe(300);
  });
});

describe("centerIfHidden", () => {
  const view = { x: 0, y: 0, zoom: 1 };

  it("leaves the view alone when a new node is already in it", () => {
    expect(centerIfHidden({ x: 100, y: 100 }, view, CANVAS)).toBeNull();
  });

  it("centres a new node that lands partly past the edge", () => {
    // An unmeasured node counts as 240 by 80.
    expect(centerIfHidden({ x: 700, y: 100 }, view, CANVAS)).toEqual({
      x: 820,
      y: 140,
    });
  });
});
