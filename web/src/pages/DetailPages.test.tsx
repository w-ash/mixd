/**
 * What every detail page does around its data: a title in each state, a missing
 * resource told apart from a failed load, and loaded data kept on screen when a
 * refresh fails.
 */
import { delay, HttpResponse, http } from "msw";
import type { ComponentType } from "react";
import { Route, Routes } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { TooltipProvider } from "#/components/ui/tooltip";
import { makeAlbumDetail } from "#/test/factories";
import { server } from "#/test/setup";
import {
  createTestQueryClient,
  renderWithProviders,
  screen,
  waitFor,
} from "#/test/test-utils";

import { AlbumDetail } from "./AlbumDetail";
import { ArtistDetail } from "./ArtistDetail";
import { PlaylistDetail } from "./PlaylistDetail";
import { TrackDetail } from "./TrackDetail";
import { WorkflowDetail } from "./WorkflowDetail";
import { WorkflowRunDetail } from "./WorkflowRunDetail";

// Mock smart-edge (CommonJS/ESM incompatibility in jsdom)
vi.mock("@jalez/react-flow-smart-edge", () => ({
  SmartBezierEdge: () => null,
}));

interface DetailPage {
  noun: string;
  Page: ComponentType;
  route: string;
  path: string;
  /** The endpoint that supplies the resource. */
  endpoint: string;
  payload: Record<string, unknown>;
  /** The page's heading once the resource has loaded. */
  heading: string;
}

const definition = { id: "w", name: "Weekly", description: "", tasks: [] };

const PAGES: DetailPage[] = [
  {
    noun: "album",
    Page: AlbumDetail,
    route: "albums/:id",
    path: "/albums/al1",
    endpoint: "*/api/v1/albums/:id",
    payload: { ...makeAlbumDetail([], { id: "al1", title: "Low Water" }) },
    heading: "Low Water",
  },
  {
    noun: "artist",
    Page: ArtistDetail,
    route: "artists/:id",
    path: "/artists/a1",
    endpoint: "*/api/v1/artists/:id",
    payload: { id: "a1", name: "Odessa Vane", track_count: 2 },
    heading: "Odessa Vane",
  },
  {
    noun: "track",
    Page: TrackDetail,
    route: "library/:id",
    path: "/library/t1",
    endpoint: "*/api/v1/tracks/:id",
    payload: {
      id: "t1",
      title: "Saltmarsh",
      artists: [{ name: "Halden Fjord" }],
      connector_mappings: [],
      like_status: {},
      play_summary: { total_plays: 0 },
      playlists: [],
    },
    heading: "Saltmarsh",
  },
  {
    noun: "playlist",
    Page: PlaylistDetail,
    route: "playlists/:id",
    path: "/playlists/p1",
    endpoint: "*/api/v1/playlists/:id",
    payload: {
      id: "p1",
      name: "Late Night Drive",
      track_count: 0,
      connector_links: [],
    },
    heading: "Late Night Drive",
  },
  {
    noun: "workflow",
    Page: WorkflowDetail,
    route: "workflows/:id",
    path: "/workflows/w1",
    endpoint: "*/api/v1/workflows/:id",
    payload: { id: "w1", name: "Weekly Obsessions", definition },
    heading: "Weekly Obsessions",
  },
  {
    noun: "run",
    Page: WorkflowRunDetail,
    route: "workflows/:id/runs/:runId",
    path: "/workflows/w1/runs/r1",
    endpoint: "*/api/v1/workflows/:id/runs/:runId",
    payload: {
      id: "r1",
      workflow_id: "w1",
      run_number: 5,
      status: "completed",
      definition_snapshot: definition,
    },
    heading: "Run #5",
  },
];

function renderPage({ Page, route, path }: DetailPage) {
  const queryClient = createTestQueryClient();
  renderWithProviders(
    <TooltipProvider>
      <Routes>
        <Route path={route} element={<Page />} />
      </Routes>
    </TooltipProvider>,
    { routerProps: { initialEntries: [path] }, queryClient },
  );
  return queryClient;
}

const fail = (endpoint: string, status: number) =>
  server.use(
    http.get(endpoint, () =>
      HttpResponse.json({ error: { code: "X", message: "Boom" } }, { status }),
    ),
  );

describe.each(PAGES)("$noun detail page", (page) => {
  const { noun, endpoint, payload, heading } = page;

  it("titles the page while it loads", async () => {
    server.use(http.get(endpoint, () => delay("infinite")));
    renderPage(page);

    await waitFor(() => expect(document.title).toBe(`Loading ${noun} — Mixd`));
  });

  it("says in the page and its title that the resource does not exist", async () => {
    fail(endpoint, 404);
    renderPage(page);

    const notFound = `${noun[0].toUpperCase()}${noun.slice(1)} not found`;
    expect(await screen.findByRole("alert")).toHaveTextContent(notFound);
    expect(document.title).toBe(`${notFound} — Mixd`);
  });

  it("reports a failed load as a failure, not as a missing resource", async () => {
    fail(endpoint, 400);
    renderPage(page);

    const failure = `Failed to load ${noun}`;
    expect(await screen.findByRole("alert")).toHaveTextContent(failure);
    expect(document.title).toBe(`${failure} — Mixd`);
  });

  it("keeps the loaded data when a refresh fails", async () => {
    server.use(http.get(endpoint, () => HttpResponse.json(payload)));
    const queryClient = renderPage(page);
    await screen.findByRole("heading", { level: 1, name: heading });
    expect(document.title).toBe(`${heading} — Mixd`);

    fail(endpoint, 400);
    await queryClient.refetchQueries();

    await waitFor(() =>
      expect(
        queryClient
          .getQueryCache()
          .getAll()
          .some((query) => query.state.status === "error"),
      ).toBe(true),
    );
    expect(
      screen.getByRole("heading", { level: 1, name: heading }),
    ).toBeInTheDocument();
    expect(screen.queryByText(`Failed to load ${noun}`)).toBeNull();
  });

  it("replaces the loaded data when a refresh finds the resource gone", async () => {
    server.use(http.get(endpoint, () => HttpResponse.json(payload)));
    const queryClient = renderPage(page);
    await screen.findByRole("heading", { level: 1, name: heading });

    fail(endpoint, 404);
    await queryClient.refetchQueries();

    expect(
      await screen.findByText(new RegExp(`^${noun} not found$`, "i")),
    ).toBeInTheDocument();
    expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
  });
});
