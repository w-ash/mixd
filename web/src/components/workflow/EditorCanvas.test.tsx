import { act } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

// Mock smart-edge (CommonJS/ESM incompatibility in jsdom)
vi.mock("@jalez/react-flow-smart-edge", () => ({
  SmartBezierEdge: () => null,
}));

const { setViewport, viewportStore } = vi.hoisted(() => ({
  setViewport: vi.fn(),
  viewportStore: { getState: () => ({ width: 800, height: 600 }) },
}));

// Mock React Flow — EditorCanvas is fundamentally a ReactFlow wrapper. The
// stand-in renders each node through the `nodeTypes` map it receives, as
// React Flow does, so the canvas's node components are exercised.
vi.mock("@xyflow/react", async (importActual) => ({
  ...(await importActual<typeof import("@xyflow/react")>()),
  ReactFlow: ({
    nodes,
    nodeTypes,
    children,
  }: {
    nodes: { id: string; type: string; data: unknown }[];
    nodeTypes: Record<string, React.ComponentType<{ data: unknown }>>;
    children?: React.ReactNode;
  }) => (
    <div data-testid="react-flow">
      {nodes.map((node) => {
        const NodeComponent = nodeTypes[node.type];
        return <NodeComponent key={node.id} data={node.data} />;
      })}
      {children}
    </div>
  ),
  Background: () => <div data-testid="background" />,
  BackgroundVariant: { Dots: "dots" },
  Controls: () => <div data-testid="controls" />,
  MiniMap: () => <div data-testid="minimap" />,
  Handle: () => null,
  Position: { Left: "left", Right: "right" },
  useReactFlowStoreApi: () => ({ viewportStore }),
  useReactFlow: () => ({
    screenToFlowPosition: vi.fn().mockReturnValue({ x: 0, y: 0 }),
    setViewport,
  }),
}));

import { NodeChangeset } from "@xyflow/react";
import { useEditorStore } from "#/stores/editor-store";
import { renderWithProviders, screen, waitFor } from "#/test/test-utils";

import { EditorCanvas } from "./EditorCanvas";

describe("EditorCanvas", () => {
  beforeEach(() => setViewport.mockClear());

  it("renders React Flow canvas with controls", () => {
    useEditorStore.setState({ nodes: [], edges: [] });
    renderWithProviders(<EditorCanvas />);

    expect(screen.getByTestId("react-flow")).toBeInTheDocument();
    expect(screen.getByTestId("controls")).toBeInTheDocument();
    expect(screen.getByTestId("minimap")).toBeInTheDocument();
    expect(screen.getByTestId("background")).toBeInTheDocument();
  });

  it("renders each store node as its category card with its task id", () => {
    useEditorStore.setState({
      nodes: [
        {
          id: "src_1",
          type: "source",
          position: { x: 0, y: 0 },
          data: {
            taskId: "src_1",
            nodeType: "source.preferred_tracks",
            config: {},
          },
        },
        {
          id: "flt_1",
          type: "filter",
          position: { x: 200, y: 0 },
          data: {
            taskId: "flt_1",
            nodeType: "filter.play_count",
            config: { min_plays: 5 },
          },
        },
      ],
      edges: [],
    });

    renderWithProviders(<EditorCanvas />);

    expect(screen.getByText("Source")).toBeInTheDocument();
    expect(screen.getByText("src_1")).toBeInTheDocument();
    expect(screen.getByText("Filter")).toBeInTheDocument();
    expect(screen.getByText("flt_1")).toBeInTheDocument();
  });

  it("opens a workflow in view, and leaves the view alone after that", async () => {
    const definition = {
      id: "w",
      name: "W",
      tasks: [{ id: "a", type: "source.preferred_tracks" }],
    };
    useEditorStore.setState({ nodes: [], edges: [] });
    renderWithProviders(<EditorCanvas />);

    act(() => {
      useEditorStore
        .getState()
        .addNode("source.preferred_tracks", { x: 0, y: 0 });
    });
    expect(setViewport).not.toHaveBeenCalled();

    act(() => {
      const { loadWorkflow, onNodesChange } = useEditorStore.getState();
      loadWorkflow(definition, "wf-1");
      onNodesChange(
        new NodeChangeset([
          {
            id: "a",
            type: "dimensions",
            dimensions: { width: 200, height: 60 },
          },
        ]),
      );
    });
    await waitFor(() =>
      expect(setViewport).toHaveBeenCalledExactlyOnceWith(
        expect.objectContaining({ zoom: 1 }),
      ),
    );

    // A save loads the same workflow again.
    act(() => useEditorStore.getState().loadWorkflow(definition, "wf-1"));
    expect(setViewport).toHaveBeenCalledTimes(1);
  });
});
