import { act, fireEvent } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { Route, Routes } from "react-router";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { mockMatchMedia } from "#/test/test-utils";

// Mock problematic dependencies
vi.mock("@jalez/react-flow-smart-edge", () => ({
  SmartBezierEdge: () => null,
}));

vi.mock("@xyflow/react", async (importActual) => ({
  ...(await importActual<typeof import("@xyflow/react")>()),
  ReactFlow: ({ children }: { children?: React.ReactNode }) => (
    <div data-testid="react-flow">{children}</div>
  ),
  ReactFlowProvider: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
  Background: () => null,
  BackgroundVariant: { Dots: "dots" },
  Controls: () => null,
  MiniMap: () => null,
  Handle: () => null,
  Position: { Left: "left", Right: "right" },
  useReactFlowStoreApi: () => ({
    viewportStore: { getState: () => ({ width: 800, height: 600 }) },
  }),
  useReactFlow: () => ({
    fitView: vi.fn(),
    screenToFlowPosition: vi.fn().mockReturnValue({ x: 0, y: 0 }),
  }),
  useNodesInitialized: () => false,
}));

// workflow-layout loads ELK asynchronously; these tests check page composition
// and entry intent, not layout, so a synchronous stub keeps them deterministic.
vi.mock("#/lib/workflow-layout", () => ({
  layoutWorkflow: vi.fn().mockResolvedValue({ nodes: [], edges: [] }),
  buildEdges: vi.fn().mockReturnValue([]),
  generateNodeId: vi.fn().mockReturnValue("node_1"),
  createInitialNodes: vi.fn().mockReturnValue({ nodes: [], edges: [] }),
}));

import { invalidateAllTags } from "#/api/cache-tags";
import { useEditorStore } from "#/stores/editor-store";
import { server } from "#/test/setup";
import {
  createTestQueryClient,
  renderWithProviders,
  screen,
  waitFor,
} from "#/test/test-utils";

import WorkflowEditor from "./WorkflowEditor";

describe("WorkflowEditor", () => {
  it("mounts toolbar, node palette and canvas at desktop width", () => {
    renderWithProviders(<WorkflowEditor />, {
      routerProps: { initialEntries: ["/workflows/new"] },
    });

    // Toolbar
    expect(screen.getByLabelText("Workflow name")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Save/ })).toBeInTheDocument();
    // Node palette
    expect(screen.getByPlaceholderText("Search nodes...")).toBeInTheDocument();
    // Canvas, and not the small-screen placeholder
    expect(screen.getByTestId("react-flow")).toBeInTheDocument();
    expect(
      screen.queryByText("Workflow editing needs a larger screen"),
    ).not.toBeInTheDocument();
  });
});

describe("WorkflowEditor entry intent", () => {
  afterEach(() => {
    useEditorStore.getState().resetWorkflow();
  });

  it("resets a leftover draft on a blank /workflows/new entry", () => {
    // A draft left in the navigation-surviving singleton store by a prior edit.
    useEditorStore.setState({ workflowName: "Leftover draft", isDirty: true });

    renderWithProviders(<WorkflowEditor />, {
      routerProps: { initialEntries: ["/workflows/new"] },
    });

    // Blank entry wipes it — no stale canvas leaks into a fresh workflow.
    expect(useEditorStore.getState().workflowName).toBe("Untitled Workflow");
    expect(useEditorStore.getState().isDirty).toBe(false);
  });

  it("adopts a seeded draft when the route declares a seed entry", () => {
    // Import seeds the store *before* navigating with the typed seed marker.
    useEditorStore.setState({ workflowName: "Imported draft", isDirty: true });

    renderWithProviders(<WorkflowEditor />, {
      routerProps: {
        initialEntries: [
          { pathname: "/workflows/new", state: { editorEntry: "seed" } },
        ],
      },
    });

    // Seed entry keeps the draft — it must not be reset.
    expect(useEditorStore.getState().workflowName).toBe("Imported draft");
    expect(useEditorStore.getState().isDirty).toBe(true);
  });
});

describe("a workflow that is read again while it is open", () => {
  const NEWER =
    "A newer version of this workflow was saved, and your unsaved edits are still here.";

  /** What the server has. Each read gives it another `updated_at`. */
  let saved = "";
  let reads = 0;
  const answer = () =>
    HttpResponse.json({
      id: "w1",
      updated_at: `2026-12-28T10:00:0${reads}Z`,
      definition: { id: "w1", name: saved, version: "1.0", tasks: [] },
    });
  const nameOnCanvas = () => useEditorStore.getState().workflowName;
  const told = () => toast.getToasts().map((t) => "title" in t && t.title);

  async function open() {
    const queryClient = createTestQueryClient();
    renderWithProviders(
      <Routes>
        <Route path="workflows/:id/edit" element={<WorkflowEditor />} />
      </Routes>,
      {
        queryClient,
        routerProps: { initialEntries: ["/workflows/w1/edit"] },
      },
    );
    await waitFor(() => expect(nameOnCanvas()).toBe("Saved"));
    return {
      edit: () => act(() => useEditorStore.getState().setName("Edited")),
      readAgain: () => act(() => invalidateAllTags(queryClient)),
    };
  }

  beforeEach(() => {
    saved = "Saved";
    reads = 0;
    server.use(
      http.get("*/api/v1/workflows/w1", () => {
        reads += 1;
        return answer();
      }),
    );
  });

  afterEach(() => {
    toast.dismiss();
    useEditorStore.getState().resetWorkflow();
  });

  it("keeps unsaved edits after a run, and says nothing", async () => {
    const { edit, readAgain } = await open();
    edit();
    await readAgain();

    expect(reads).toBe(2);
    expect(nameOnCanvas()).toBe("Edited");
    expect(told()).toEqual([]);
  });

  it("keeps unsaved edits when a newer version was saved, and says so once", async () => {
    const { edit, readAgain } = await open();
    edit();
    saved = "Newer";
    await readAgain();
    await readAgain();

    expect(nameOnCanvas()).toBe("Edited");
    expect(useEditorStore.getState().isDirty).toBe(true);
    expect(told()).toEqual([NEWER]);
  });

  it("shows a newer version when nothing is unsaved", async () => {
    const { readAgain } = await open();
    saved = "Newer";
    await readAgain();

    expect(nameOnCanvas()).toBe("Newer");
    expect(told()).toEqual([]);
  });

  it.each([
    ["and shows it", false],
    ["also when it is read before the save is answered", true],
  ])(
    "takes the user's own save for no newer version, %s",
    async (_, isRead) => {
      const taken = Promise.withResolvers<void>();
      server.use(
        http.patch("*/api/v1/workflows/w1", async () => {
          saved = "Edited";
          await taken.promise;
          return answer();
        }),
      );
      const { edit, readAgain } = await open();
      edit();
      fireEvent.click(screen.getByRole("button", { name: "Save" }));
      await waitFor(() => expect(saved).toBe("Edited"));
      if (isRead) await readAgain();
      expect(told()).toEqual([]);
      taken.resolve();

      await waitFor(() => expect(told()).toEqual(["Workflow saved"]));
      expect(nameOnCanvas()).toBe("Edited");
      expect(useEditorStore.getState().isDirty).toBe(false);
    },
  );
});

describe("WorkflowEditor mobile gate", () => {
  afterEach(() => {
    mockMatchMedia(1280);
  });

  function renderEditAtMobile(path: string) {
    return renderWithProviders(
      <Routes>
        <Route path="workflows/:id/edit" element={<WorkflowEditor />} />
      </Routes>,
      { routerProps: { initialEntries: [path] } },
    );
  }

  it("renders the placeholder below lg: instead of mounting React Flow", () => {
    mockMatchMedia(390);
    renderEditAtMobile("/workflows/abc/edit");

    expect(
      screen.getByText("Workflow editing needs a larger screen"),
    ).toBeInTheDocument();
    expect(screen.queryByTestId("react-flow")).not.toBeInTheDocument();
  });

  it("placeholder's primary CTA links to the workflow's runs view", () => {
    mockMatchMedia(390);
    renderEditAtMobile("/workflows/abc/edit");

    const cta = screen.getByRole("link", { name: /View runs/ });
    expect(cta).toHaveAttribute("href", "/workflows/abc");
  });
});
