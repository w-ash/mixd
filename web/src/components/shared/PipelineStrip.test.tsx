import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { WorkflowTaskDefSchemaInput } from "#/api/generated/model";
import type { NodeStatus } from "#/lib/sse-types";
import { PipelineStrip } from "./PipelineStrip";

const mockTasks: WorkflowTaskDefSchemaInput[] = [
  {
    id: "source",
    type: "source.preferred_tracks",
    config: { service: "spotify" },
    upstream: [],
  },
  {
    id: "filter",
    type: "filter.play_count",
    config: { min_plays: 8 },
    upstream: ["source"],
  },
  {
    id: "dest",
    type: "destination.playlist",
    config: { name: "Test" },
    upstream: ["filter"],
  },
];

describe("PipelineStrip", () => {
  it("renders correct number of node dots with labels", () => {
    render(<PipelineStrip tasks={mockTasks} />);

    expect(screen.getByText("Source")).toBeInTheDocument();
    expect(screen.getByText("Filter")).toBeInTheDocument();
    expect(screen.getByText("Destination")).toBeInTheDocument();
  });

  it("returns null for empty tasks", () => {
    const { container } = render(<PipelineStrip tasks={[]} />);
    expect(container.firstChild).toBeNull();
  });

  it("shows node tooltips with type info", () => {
    render(<PipelineStrip tasks={mockTasks} />);

    expect(screen.getByTitle("Source: source")).toBeInTheDocument();
    expect(screen.getByTitle("Filter: filter")).toBeInTheDocument();
    expect(screen.getByTitle("Destination: dest")).toBeInTheDocument();
  });

  it("names the running step and its position during execution", () => {
    const statuses = new Map<string, NodeStatus>([
      [
        "source",
        {
          nodeId: "source",
          nodeType: "source.preferred_tracks",
          status: "completed",
          executionOrder: 1,
          totalNodes: 3,
        },
      ],
      [
        "filter",
        {
          nodeId: "filter",
          nodeType: "filter.play_count",
          status: "running",
          executionOrder: 2,
          totalNodes: 3,
        },
      ],
    ]);

    render(
      <PipelineStrip tasks={mockTasks} nodeStatuses={statuses} isExecuting />,
    );

    expect(screen.getByText("Step 2/3 — Filter")).toBeInTheDocument();
  });

  it("shows no progress copy when not executing", () => {
    render(<PipelineStrip tasks={mockTasks} />);

    // Idle must not fall into the pre-first-event "Initializing…" state.
    expect(screen.queryByText("Initializing…")).not.toBeInTheDocument();
    expect(screen.queryByText(/Step/)).not.toBeInTheDocument();
  });

  it("shows initializing state when executing with no statuses yet", () => {
    render(<PipelineStrip tasks={mockTasks} isExecuting />);

    // Progress section visible with initializing text
    expect(screen.getByText("Initializing…")).toBeInTheDocument();
    // No step counter since no node statuses exist
    expect(screen.queryByText(/Step/)).not.toBeInTheDocument();
  });

  it("shows accepted-and-starting copy after run_accepted before first node", () => {
    render(<PipelineStrip tasks={mockTasks} isExecuting runAccepted />);

    // Closes the cold-start dead-air gap: server has accepted the run,
    // Prefect is warming. Distinguishes from the pre-run_accepted state
    // where the route hasn't returned yet.
    expect(
      screen.getByText("Workflow accepted — starting pipeline…"),
    ).toBeInTheDocument();
    expect(screen.queryByText("Initializing…")).not.toBeInTheDocument();
  });

  it("names each step's state for assistive technology", () => {
    const step = (
      nodeId: string,
      status: NodeStatus["status"],
      executionOrder: number,
    ): [string, NodeStatus] => [
      nodeId,
      { nodeId, nodeType: nodeId, status, executionOrder, totalNodes: 3 },
    ];

    render(
      <PipelineStrip
        tasks={mockTasks}
        nodeStatuses={
          new Map([step("source", "completed", 1), step("filter", "failed", 2)])
        }
      />,
    );

    const [source, filter, destination] = screen.getAllByRole("listitem");
    expect(within(source).getByRole("img")).toHaveAccessibleName("Completed");
    expect(within(filter).getByRole("img")).toHaveAccessibleName("Failed");
    expect(within(destination).queryByRole("img")).not.toBeInTheDocument();
  });
});
