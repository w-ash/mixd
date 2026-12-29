import type { Node } from "@xyflow/react";
import { describe, expect, it } from "vitest";

import {
  centerIfHidden,
  layoutWorkflow,
  measuredSizes,
  openingViewport,
  positionAfterLast,
} from "./workflow-layout";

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
    top: position.y * view.zoom + view.y,
    bottom: (position.y + (measured?.height ?? 0)) * view.zoom + view.y,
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

  it("shows a tall graph from its highest step to its lowest", () => {
    const nodes = [box(0, 400), box(300, 100), box(600, 710)];

    const view = openingViewport(nodes, CANVAS);

    // 690 high at 80%, with a margin of 24 above and below.
    expect(onCanvas(nodes[1], view).top).toBeCloseTo(24);
    expect(onCanvas(nodes[2], view).bottom).toBeCloseTo(576);
  });

  it("shows the whole graph when it just fits at the smallest readable size", () => {
    const nodes = [box(0, 0), box(800, 300)];

    // 1000 wide at 75%, and a margin of 24 at each side.
    const view = openingViewport(nodes, { width: 798, height: 600 });

    expect(view.zoom).toBe(0.75);
    const { top } = onCanvas(nodes[0], view);
    const { bottom } = onCanvas(nodes[1], view);
    expect(top).toBeCloseTo(600 - bottom);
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

describe("centerIfHidden on a canvas that is moved and zoomed out", () => {
  // At 50%, a node of 240 by 80 covers 120 by 40.
  const view = { x: 100, y: 50, zoom: 0.5 };

  it.each([
    ["top left", { x: -200, y: -100 }],
    ["bottom right", { x: 1160, y: 1020 }],
  ])("counts a node that touches the %s corner as in view", (_name, at) => {
    expect(centerIfHidden(at, view, CANVAS)).toBeNull();
  });

  it.each([
    ["left", { x: -202, y: 0 }, { x: -82, y: 40 }],
    ["top", { x: 0, y: -102 }, { x: 120, y: -62 }],
    ["right", { x: 1162, y: 0 }, { x: 1282, y: 40 }],
    ["bottom", { x: 0, y: 1022 }, { x: 120, y: 1062 }],
  ])("centres a node that is past the %s edge", (_name, at, center) => {
    expect(centerIfHidden(at, view, CANVAS)).toEqual(center);
  });
});

describe("positionAfterLast", () => {
  it("puts a new node after the rightmost one, in the same row", () => {
    expect(positionAfterLast([box(0), box(500, 60), box(250)])).toEqual({
      x: 748,
      y: 60,
    });
  });

  it("puts the first node at the origin", () => {
    expect(positionAfterLast([])).toEqual({ x: 0, y: 0 });
  });
});

describe("measuredSizes", () => {
  it("leaves out a node until both of its sizes are known", () => {
    const nodes: Node[] = [
      { ...box(0), measured: undefined },
      { ...box(1), measured: { width: 200 } },
      box(2, 0, 310),
    ];
    expect([...measuredSizes(nodes)]).toEqual([
      ["n2", { width: 310, height: 80 }],
    ]);
  });
});

describe("layoutWorkflow", () => {
  it("keeps each node's measured size, for what is placed by it later", async () => {
    const { nodes } = await layoutWorkflow(
      [
        {
          id: "src",
          type: "source.preferred_tracks",
          config: {},
          upstream: [],
        },
      ],
      new Map([["src", { width: 310, height: 96 }]]),
    );

    expect(nodes[0].measured).toEqual({ width: 310, height: 96 });
  });
});
