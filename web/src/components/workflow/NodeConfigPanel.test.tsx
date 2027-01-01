import type { Node } from "@xyflow/react";
import { HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type {
  ConfigFieldSchema,
  NodeTypeInfoSchema,
} from "#/api/generated/model";

// Mock smart-edge (transitive dep via WorkflowGraph chain)
vi.mock("@jalez/react-flow-smart-edge", () => ({
  SmartBezierEdge: () => null,
}));

vi.mock("@xyflow/react", () => ({
  Handle: () => null,
  Position: { Left: "left", Right: "right" },
  ReactFlowProvider: ({ children }: { children: React.ReactNode }) => children,
  useReactFlow: () => ({ fitView: vi.fn() }),
  useNodesInitialized: () => false,
}));

// The editor store imports the ELK layout module; layout is not under test
// here, so stub it to keep the async ELK worker out of jsdom.
vi.mock("#/lib/workflow-layout", () => ({
  layoutWorkflow: vi.fn().mockResolvedValue({ nodes: [], edges: [] }),
  buildEdges: vi.fn().mockReturnValue([]),
  generateNodeId: vi.fn().mockReturnValue("node_1"),
  createInitialNodes: vi.fn().mockReturnValue({ nodes: [], edges: [] }),
}));

import { useEditorStore } from "#/stores/editor-store";
import { APPLE, SPOTIFY, serveConnectors } from "#/test/connector-list";
import { makeConnectorPlaylistBrowse } from "#/test/factories";
import { server } from "#/test/setup";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
} from "#/test/test-utils";
import { NodeConfigPanel } from "./NodeConfigPanel";

const PRIMARY_INPUT: ConfigFieldSchema = {
  key: "primary_input",
  label: "Primary Input",
  field_type: "task_ref",
  required: false,
  options: [],
};

const SERVICE_AND_PLAYLIST: ConfigFieldSchema[] = [
  {
    key: "playlist_id",
    label: "Playlist",
    field_type: "string",
    required: true,
    options: [],
  },
  {
    key: "connector",
    label: "Service",
    field_type: "select",
    required: false,
    options: [
      { value: "apple", label: "Apple Music" },
      { value: "spotify", label: "Spotify" },
    ],
  },
];

const NODE_TYPES: NodeTypeInfoSchema[] = [
  {
    type: "source.playlist",
    category: "source",
    description: "Fetch a playlist",
    config_fields: SERVICE_AND_PLAYLIST,
  },
  {
    type: "destination.update_playlist",
    category: "destination",
    description: "Write to a playlist",
    config_fields: [
      ...SERVICE_AND_PLAYLIST,
      {
        key: "max_new_songs",
        label: "Most new songs",
        field_type: "number",
        required: false,
        default: 100,
        options: [],
        visible_when: { connector: ["apple"] },
      },
    ],
  },
  {
    type: "destination.create_playlist",
    category: "destination",
    description: "Make a playlist",
    config_fields: [
      SERVICE_AND_PLAYLIST[1],
      {
        key: "public",
        label: "Public, with a link",
        field_type: "boolean",
        required: false,
        default: false,
        description: "It shows on your profile, with your name.",
        options: [],
        visible_when: { connector: ["apple"] },
      },
    ],
  },
  {
    type: "source.preferred_tracks",
    category: "source",
    description: "Fetch rated tracks",
    config_fields: [],
  },
  {
    type: "filter.by_tracks",
    category: "filter",
    description: "Exclude tracks present in another input",
    config_fields: [
      {
        key: "exclusion_source",
        label: "Exclusion Source",
        field_type: "task_ref",
        required: true,
        options: [],
      },
      PRIMARY_INPUT,
    ],
  },
  {
    type: "enricher.play_history",
    category: "enricher",
    description: "Attach play-history metrics",
    config_fields: [
      {
        key: "metrics",
        label: "Metrics",
        field_type: "multi_select",
        required: false,
        default: ["total_plays", "last_played_dates"],
        options: [
          { value: "total_plays", label: "Total Plays" },
          { value: "last_played_dates", label: "Last Played" },
          { value: "period_plays", label: "Period Plays" },
        ],
      },
      PRIMARY_INPUT,
    ],
  },
  {
    type: "sorter.by_metric",
    category: "sorter",
    description: "Sort by a metric",
    config_fields: [
      {
        key: "reverse",
        label: "Highest First",
        field_type: "boolean",
        required: false,
        default: true,
        options: [],
      },
      PRIMARY_INPUT,
    ],
  },
];

function makeNode(
  id: string,
  nodeType: string,
  config: Record<string, unknown> = {},
): Node {
  return {
    id,
    type: nodeType.split(".")[0],
    position: { x: 0, y: 0 },
    data: { taskId: id, nodeType, config },
  };
}

function edge(source: string, target: string) {
  return { id: `e-${source}-${target}`, source, target };
}

function selectedConfig(): Record<string, unknown> {
  const s = useEditorStore.getState();
  const node = s.nodes.find((n) => n.id === s.selectedNodeId);
  return (node?.data.config as Record<string, unknown>) ?? {};
}

describe("NodeConfigPanel", () => {
  beforeEach(() => {
    server.use(
      http.get("*/api/v1/workflows/nodes", () =>
        HttpResponse.json(NODE_TYPES, { status: 200 }),
      ),
    );
  });

  it("renders nothing when no node is selected", () => {
    useEditorStore.setState({ selectedNodeId: null, nodes: [] });
    const { container } = renderWithProviders(<NodeConfigPanel />);
    // Panel is hidden — no visible content
    expect(container.textContent).toBe("");
  });

  it("shows the selected node's category and task id, and Close deselects it", async () => {
    const user = userEvent.setup();
    useEditorStore.setState({
      selectedNodeId: "src_1",
      nodes: [makeNode("src_1", "source.preferred_tracks")],
      edges: [],
    });

    renderWithProviders(<NodeConfigPanel />);

    expect(screen.getByText("Source")).toBeInTheDocument();
    expect(screen.getByLabelText("Task ID")).toHaveValue("src_1");

    await user.click(screen.getByRole("button", { name: "Close panel" }));
    expect(useEditorStore.getState().selectedNodeId).toBeNull();
  });

  it("shows no-config message for nodes without schema", () => {
    useEditorStore.setState({
      selectedNodeId: "src_1",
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
      ],
      edges: [],
    });

    renderWithProviders(<NodeConfigPanel />);
    expect(screen.getByText("No configuration needed")).toBeInTheDocument();
  });

  it("shows a field only for the choices it goes with, and drops what it hides", async () => {
    useEditorStore.setState({
      selectedNodeId: "save",
      nodes: [
        makeNode("save", "destination.create_playlist", {
          connector: "apple",
          public: true,
        }),
      ],
      edges: [],
    });
    renderWithProviders(<NodeConfigPanel />);

    expect(
      await screen.findByRole("switch", { name: "Public, with a link" }),
    ).toBeChecked();
    expect(
      screen.getByText("It shows on your profile, with your name."),
    ).toBeInTheDocument();

    await userEvent.click(screen.getByRole("combobox", { name: "Service" }));
    await userEvent.click(
      await screen.findByRole("option", { name: "Spotify" }),
    );

    expect(selectedConfig()).toEqual({ connector: "spotify" });
    expect(
      screen.queryByRole("switch", { name: "Public, with a link" }),
    ).not.toBeInTheDocument();
  });

  describe("task_ref fields", () => {
    it("renders a disabled picker with a hint when nothing is connected", async () => {
      useEditorStore.setState({
        selectedNodeId: "filter_1",
        nodes: [makeNode("filter_1", "filter.by_tracks")],
        edges: [],
      });

      renderWithProviders(<NodeConfigPanel />);

      const picker = await screen.findByLabelText(/Exclusion Source/);
      expect(picker).toBeDisabled();
      expect(picker).toHaveTextContent("Connect an upstream node first");
    });

    it("offers the upstream tasks and writes the chosen id to config", async () => {
      const user = userEvent.setup();
      useEditorStore.setState({
        selectedNodeId: "filter_1",
        nodes: [
          makeNode("src_1", "source.preferred_tracks"),
          makeNode("src_2", "source.preferred_tracks"),
          makeNode("filter_1", "filter.by_tracks"),
        ],
        edges: [edge("src_1", "filter_1"), edge("src_2", "filter_1")],
      });

      renderWithProviders(<NodeConfigPanel />);

      const picker = await screen.findByLabelText(/Exclusion Source/);
      expect(picker).toBeEnabled();
      await user.click(picker);
      await user.click(await screen.findByRole("option", { name: /src_2/ }));

      expect(selectedConfig()).toEqual({ exclusion_source: "src_2" });
    });

    it("hides primary_input with a single upstream and shows it with two", async () => {
      useEditorStore.setState({
        selectedNodeId: "filter_1",
        nodes: [
          makeNode("src_1", "source.preferred_tracks"),
          makeNode("src_2", "source.preferred_tracks"),
          makeNode("filter_1", "filter.by_tracks"),
        ],
        edges: [edge("src_1", "filter_1")],
      });

      renderWithProviders(<NodeConfigPanel />);

      await screen.findByLabelText(/Exclusion Source/);
      expect(screen.queryByText("Primary Input")).not.toBeInTheDocument();

      useEditorStore.setState({
        edges: [edge("src_1", "filter_1"), edge("src_2", "filter_1")],
      });

      await waitFor(() => {
        expect(screen.getByText("Primary Input")).toBeInTheDocument();
      });
    });
  });

  describe("multi_select fields", () => {
    it("pre-checks the declared default without touching config", async () => {
      useEditorStore.setState({
        selectedNodeId: "enrich_1",
        nodes: [makeNode("enrich_1", "enricher.play_history")],
        edges: [],
      });

      renderWithProviders(<NodeConfigPanel />);

      expect(await screen.findByLabelText("Total Plays")).toBeChecked();
      expect(screen.getByLabelText("Last Played")).toBeChecked();
      expect(screen.getByLabelText("Period Plays")).not.toBeChecked();
      expect(selectedConfig()).toEqual({});
    });

    it("writes the whole selection on toggle and drops the key when emptied", async () => {
      const user = userEvent.setup();
      useEditorStore.setState({
        selectedNodeId: "enrich_1",
        nodes: [
          makeNode("enrich_1", "enricher.play_history", {
            metrics: ["period_plays"],
          }),
        ],
        edges: [],
      });

      renderWithProviders(<NodeConfigPanel />);

      await user.click(await screen.findByLabelText("Total Plays"));
      expect(selectedConfig()).toEqual({
        metrics: ["total_plays", "period_plays"],
      });

      await user.click(screen.getByLabelText("Total Plays"));
      await user.click(screen.getByLabelText("Period Plays"));
      expect(selectedConfig()).toEqual({});
    });
  });

  describe("boolean fields", () => {
    it("shows a true default as on and only writes config on toggle", async () => {
      const user = userEvent.setup();
      useEditorStore.setState({
        selectedNodeId: "sort_1",
        nodes: [makeNode("sort_1", "sorter.by_metric")],
        edges: [],
      });

      renderWithProviders(<NodeConfigPanel />);

      const toggle = await screen.findByLabelText(/Highest First/);
      expect(toggle).toHaveAttribute("aria-checked", "true");
      expect(selectedConfig()).toEqual({});

      await user.click(toggle);
      expect(selectedConfig()).toEqual({ reverse: false });
    });

    it.each([
      ["false", "false"],
      ["true", "true"],
    ])(
      "reads the legacy string %s as the switch state",
      async (saved, ariaChecked) => {
        useEditorStore.setState({
          selectedNodeId: "sort_1",
          nodes: [makeNode("sort_1", "sorter.by_metric", { reverse: saved })],
          edges: [],
        });

        renderWithProviders(<NodeConfigPanel />);

        const toggle = await screen.findByLabelText(/Highest First/);
        expect(toggle).toHaveAttribute("aria-checked", ariaChecked);
      },
    );

    it("persists a real boolean when a legacy string value is toggled", async () => {
      const user = userEvent.setup();
      useEditorStore.setState({
        selectedNodeId: "sort_1",
        nodes: [makeNode("sort_1", "sorter.by_metric", { reverse: "false" })],
        edges: [],
      });

      renderWithProviders(<NodeConfigPanel />);

      await user.click(await screen.findByLabelText(/Highest First/));
      expect(selectedConfig()).toEqual({ reverse: true });
    });
  });

  describe("a playlist on a service", () => {
    const MINE = makeConnectorPlaylistBrowse({
      connector_playlist_identifier: "p.mine",
      name: "Sunday Drive",
    });
    const THEIRS = makeConnectorPlaylistBrowse({
      connector_playlist_identifier: "p.theirs",
      name: "Today's Hits",
      can_add: false,
    });

    function renderStep(nodeType: string, config: Record<string, unknown>) {
      serveConnectors(APPLE, SPOTIFY);
      server.use(
        http.get("*/api/v1/connectors/:service/playlists", () =>
          HttpResponse.json({
            data: [MINE, THEIRS],
            from_cache: true,
            fetched_at: "2026-12-01T10:00:00Z",
          }),
        ),
      );
      useEditorStore.setState({
        selectedNodeId: "step",
        nodes: [makeNode("step", nodeType, config)],
        edges: [],
      });
      renderWithProviders(<NodeConfigPanel />);
    }

    it("is picked from the service's list, among those that take songs", async () => {
      const user = userEvent.setup();
      renderStep("destination.update_playlist", { connector: "apple" });

      await user.click(
        await screen.findByRole("button", {
          name: "Browse Apple Music playlists",
        }),
      );
      const row = await screen.findByRole("button", { name: /Sunday Drive/ });
      expect(screen.queryByText("Today's Hits")).not.toBeInTheDocument();
      await user.click(row);

      expect(
        await screen.findByRole("button", { name: "Selected: Sunday Drive" }),
      ).toBeInTheDocument();
      expect(selectedConfig()).toEqual({
        connector: "apple",
        playlist_id: "p.mine",
      });
    });

    it("can be one that takes no songs, where the step only reads", async () => {
      renderStep("source.playlist", { connector: "apple" });

      await userEvent.click(
        await screen.findByRole("button", {
          name: "Browse Apple Music playlists",
        }),
      );
      expect(await screen.findByText("Today's Hits")).toBeInTheDocument();
    });

    it("is dropped when the step changes to another service", async () => {
      const user = userEvent.setup();
      renderStep("source.playlist", {
        connector: "apple",
        playlist_id: "p.mine",
      });

      await user.click(await screen.findByLabelText("Service"));
      await user.click(await screen.findByRole("option", { name: "Spotify" }));

      expect(selectedConfig()).toEqual({ connector: "spotify" });
    });

    it("stays when the user names its service afterwards", async () => {
      const user = userEvent.setup();
      renderStep("source.playlist", { playlist_id: "p.mine" });

      await user.click(await screen.findByLabelText("Service"));
      await user.click(
        await screen.findByRole("option", { name: "Apple Music" }),
      );

      expect(selectedConfig()).toEqual({
        connector: "apple",
        playlist_id: "p.mine",
      });
    });

    it("has a limit of new songs only where mixd can't remove them", async () => {
      renderStep("destination.update_playlist", { connector: "apple" });

      expect(await screen.findByLabelText("Most new songs")).toHaveAttribute(
        "placeholder",
        "100",
      );
      await userEvent.click(screen.getByLabelText("Service"));
      await userEvent.click(
        await screen.findByRole("option", { name: "Spotify" }),
      );
      expect(screen.queryByLabelText("Most new songs")).not.toBeInTheDocument();
    });
  });
});
