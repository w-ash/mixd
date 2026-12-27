import { act } from "@testing-library/react";
import { delay, HttpResponse, http } from "msw";
import { Route, Routes, useLocation } from "react-router";
import { describe, expect, it } from "vitest";

import { BackLink } from "#/components/shared/BackLink";
import { APPLE, SPOTIFY, serveConnectors } from "#/test/connector-list";
import {
  makeConnectorMetadata,
  makeConnectorPlaylistBrowse,
  makePlaylistSummary,
} from "#/test/factories";
import { server } from "#/test/setup";
import {
  createTestQueryClient,
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
} from "#/test/test-utils";

import { Playlists } from "./Playlists";

const NIGHT = makePlaylistSummary({ id: "p1", name: "Late Night Drive" });
const KITCHEN = makePlaylistSummary({ id: "p2", name: "Friday Kitchen" });

/** Serve a searchable list, and collect the query of each request. */
function servePlaylists(total?: number) {
  const requests: Record<string, string>[] = [];
  server.use(
    http.get("*/api/v1/playlists", ({ request }) => {
      const query = new URL(request.url).searchParams;
      requests.push(Object.fromEntries(query));
      const q = query.get("q") ?? "";
      const data = [NIGHT, KITCHEN].filter((p) =>
        p.name.toLowerCase().includes(q),
      );
      return HttpResponse.json({
        data,
        total: total ?? data.length,
        limit: 50,
        offset: Number(query.get("offset")),
      });
    }),
  );
  return requests;
}

function CurrentUrl() {
  const { pathname, search } = useLocation();
  return <output>{pathname + search}</output>;
}

function renderAt(url: string) {
  renderWithProviders(
    <>
      <Routes>
        <Route path="/playlists" element={<Playlists />} />
        <Route
          path="/playlists/:id"
          element={<BackLink to="/playlists">Playlists</BackLink>}
        />
      </Routes>
      <CurrentUrl />
    </>,
    { routerProps: { initialEntries: [url] } },
  );
}

const url = () => screen.getByRole("status").textContent;

describe("Playlists page in the URL", () => {
  it("opens the last page for a link past the end", async () => {
    const offsets: number[] = [];
    server.use(
      http.get("*/api/v1/playlists", ({ request }) => {
        const offset = Number(new URL(request.url).searchParams.get("offset"));
        offsets.push(offset);
        return HttpResponse.json({
          data: offset === 100 ? [KITCHEN] : [],
          total: 101,
          limit: 50,
          offset,
        });
      }),
    );
    renderAt("/playlists?q=kitchen&page=99");

    expect(await screen.findByText("Friday Kitchen")).toBeInTheDocument();
    expect(offsets).toEqual([4900, 100]);
    expect(url()).toBe("/playlists?q=kitchen&page=3");
  });
});

describe("Playlists search and sort", () => {
  it("searches from page 1, and keeps the search in the URL", async () => {
    const requests = servePlaylists(120);
    renderAt("/playlists?page=2");
    await screen.findByText("Friday Kitchen");

    await userEvent.type(screen.getByLabelText("Search playlists"), "night");

    await waitFor(() =>
      expect(screen.queryByText("Friday Kitchen")).not.toBeInTheDocument(),
    );
    expect(screen.getByText("Late Night Drive")).toBeInTheDocument();
    expect(requests.at(-1)).toEqual({
      q: "night",
      sort: "updated_at_desc",
      limit: "50",
      offset: "0",
    });
    expect(url()).toBe("/playlists?q=night");
  });

  it("waits for the reply, not the last empty result, after a new search", async () => {
    servePlaylists();
    renderAt("/playlists?q=polka");
    await screen.findByText("No matching playlists");

    const reply = Promise.withResolvers<void>();
    server.use(
      http.get("*/api/v1/playlists", async () => {
        await reply.promise;
        return HttpResponse.json({
          data: [NIGHT],
          total: 1,
          limit: 50,
          offset: 0,
        });
      }),
    );
    await userEvent.type(
      screen.getByLabelText("Search playlists"),
      "night{Enter}",
      { initialSelectionStart: 0, initialSelectionEnd: "polka".length },
    );

    await waitFor(() => expect(url()).toBe("/playlists?q=night"));
    expect(screen.queryByText("No matching playlists")).not.toBeInTheDocument();
    expect(
      document.querySelector('[data-slot="skeleton"]'),
    ).toBeInTheDocument();
    reply.resolve();
    expect(await screen.findByText("Late Night Drive")).toBeInTheDocument();
  });

  it("sends one request for a word typed without a pause", async () => {
    const requests = servePlaylists();
    renderAt("/playlists?page=2");
    await screen.findByText("Friday Kitchen");

    await userEvent.type(screen.getByLabelText("Search playlists"), "night");
    await waitFor(() => expect(url()).toBe("/playlists?q=night"));

    await waitFor(() => expect(requests.at(-1)?.q).toBe("night"));
    expect(requests.map(({ q }) => q)).toEqual([undefined, "night"]);
  });

  it("sorts by a column header, from page 1", async () => {
    const requests = servePlaylists(120);
    renderAt("/playlists?page=2");
    await screen.findByText("Friday Kitchen");

    await userEvent.click(
      screen.getByRole("button", { name: "Sort by Name ascending" }),
    );

    await waitFor(() => expect(requests.at(-1)?.sort).toBe("name_asc"));
    expect(requests.at(-1)?.offset).toBe("0");
    expect(url()).toBe("/playlists?sort=name_asc");
  });

  it("sorts from the menu that the card list shows", async () => {
    const requests = servePlaylists();
    renderAt("/playlists");
    await screen.findByText("Friday Kitchen");

    await userEvent.click(
      screen.getByRole("combobox", { name: "Sort playlists" }),
    );
    await userEvent.click(screen.getByRole("option", { name: "Most tracks" }));

    await waitFor(() => expect(requests.at(-1)?.sort).toBe("track_count_desc"));
    expect(url()).toBe("/playlists?sort=track_count_desc");
  });

  it("restores the search, the sort, and the page from the URL", async () => {
    const requests = servePlaylists(150);
    renderAt("/playlists?q=night&sort=name_desc&page=2");
    await screen.findByText("Late Night Drive");

    expect(requests).toEqual([
      { q: "night", sort: "name_desc", limit: "50", offset: "50" },
    ]);
    expect(screen.getByLabelText("Search playlists")).toHaveValue("night");
    expect(screen.getByRole("columnheader", { name: /Name/ })).toHaveAttribute(
      "aria-sort",
      "descending",
    );
    expect(screen.getByRole("link", { current: "page" })).toHaveTextContent(
      "2",
    );
  });

  it("gives a playlist's page the way back to the same list", async () => {
    servePlaylists(150);
    renderAt("/playlists?q=night&sort=name_desc&page=2");

    await userEvent.click(
      await screen.findByRole("link", { name: "Late Night Drive" }),
    );
    expect(url()).toBe("/playlists/p1");
    await userEvent.click(screen.getByRole("link", { name: "Playlists" }));

    expect(url()).toBe("/playlists?q=night&sort=name_desc&page=2");
    expect(await screen.findByLabelText("Search playlists")).toHaveValue(
      "night",
    );
  });

  it("shows no first-run message while a cleared search loads", async () => {
    servePlaylists();
    renderAt("/playlists?q=polka");
    await screen.findByText("No matching playlists");
    server.use(http.get("*/api/v1/playlists", () => delay("infinite")));

    await userEvent.click(screen.getByRole("button", { name: "Clear search" }));

    await waitFor(() => expect(url()).toBe("/playlists"));
    expect(screen.queryByText("No playlists yet")).not.toBeInTheDocument();
    expect(
      document.querySelector('[data-slot="skeleton"]'),
    ).toBeInTheDocument();
  });

  it("offers to clear a search that matches nothing", async () => {
    servePlaylists();
    renderAt("/playlists?q=polka&sort=name_asc");
    await screen.findByText("No matching playlists");
    expect(screen.queryByText("No playlists yet")).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Clear search" }));

    expect(await screen.findByText("Friday Kitchen")).toBeInTheDocument();
    expect(screen.getByLabelText("Search playlists")).toHaveValue("");
    expect(url()).toBe("/playlists?sort=name_asc");
  });
});

describe("Playlists", () => {
  it("says the sync status of each linked service in words", async () => {
    server.use(
      http.get("*/api/v1/playlists", () =>
        HttpResponse.json({
          data: [
            makePlaylistSummary({
              connector_links: [
                {
                  connector_name: "spotify",
                  sync_direction: "pull",
                  sync_status: "synced",
                },
                {
                  connector_name: "lastfm",
                  sync_direction: "push",
                  sync_status: "error",
                },
              ],
            }),
          ],
          total: 1,
          limit: 50,
          offset: 0,
        }),
      ),
    );
    renderWithProviders(<Playlists />);

    const row = await screen.findByRole("row", { name: /Test Playlist/ });
    expect(row).toHaveTextContent(/Spotify\s*Synced\s*Last\.fm\s*Sync failed/);
  });

  it("keeps the loaded rows on screen when a background refresh fails", async () => {
    servePlaylists();
    const queryClient = createTestQueryClient();
    renderWithProviders(<Playlists />, { queryClient });
    await screen.findByText("Friday Kitchen");

    server.use(
      http.get("*/api/v1/playlists", () =>
        HttpResponse.json(
          { error: { code: "BAD_REQUEST", message: "Boom" } },
          { status: 400 },
        ),
      ),
    );
    await act(() => queryClient.refetchQueries());

    expect(
      queryClient
        .getQueryCache()
        .find({ queryKey: ["/api/v1/playlists"], exact: false })?.state.status,
    ).toBe("error");
    expect(screen.getByText("Friday Kitchen")).toBeInTheDocument();
    expect(
      screen.queryByText("Failed to load playlists"),
    ).not.toBeInTheDocument();
  });

  it("renders loading skeleton initially", () => {
    renderWithProviders(<Playlists />);

    // Skeleton elements should be present during loading
    const skeletons = document.querySelectorAll('[data-slot="skeleton"]');
    expect(skeletons.length).toBeGreaterThan(0);
  });

  it("renders playlist table when API returns data", async () => {
    const playlists = [
      makePlaylistSummary({
        id: "019d0000-0000-7000-8000-000000000001",
        name: "Chill Vibes",
        description: "Relaxing tracks",
        track_count: 42,
      }),
      makePlaylistSummary({
        id: "019d0000-0000-7000-8000-000000000002",
        name: "Workout Mix",
        description: null,
        track_count: 18,
        connector_links: [
          {
            connector_name: "spotify",
            sync_direction: "push",
            sync_status: "synced",
          },
          {
            connector_name: "lastfm",
            sync_direction: "pull",
            sync_status: "never_synced",
          },
        ],
        updated_at: "2026-02-20T08:30:00Z",
      }),
    ];
    server.use(
      http.get("*/api/v1/playlists", () => {
        return HttpResponse.json(
          { data: playlists, total: 2, limit: 50, offset: 0 },
          { status: 200 },
        );
      }),
    );

    renderWithProviders(<Playlists />);

    await waitFor(() => {
      expect(screen.getAllByText("Chill Vibes").length).toBeGreaterThan(0);
    });

    expect(screen.getAllByText("Workout Mix").length).toBeGreaterThan(0);
    expect(screen.getByText("42")).toBeInTheDocument();
    expect(screen.getByText("18")).toBeInTheDocument();
    expect(screen.getAllByText("Relaxing tracks").length).toBeGreaterThan(0);
  });

  it("renders empty state when API returns no playlists", async () => {
    server.use(
      http.get("*/api/v1/playlists", () => {
        return HttpResponse.json(
          { data: [], total: 0, limit: 50, offset: 0 },
          { status: 200 },
        );
      }),
    );

    renderWithProviders(<Playlists />);

    await waitFor(() => {
      expect(screen.getByText("No playlists yet")).toBeInTheDocument();
    });
  });

  it("renders error state when API fails", async () => {
    server.use(
      http.get("*/api/v1/playlists", () => {
        return HttpResponse.json(
          { error: { code: "INTERNAL_ERROR", message: "Server error" } },
          { status: 500 },
        );
      }),
    );

    renderWithProviders(<Playlists />);

    await waitFor(() => {
      expect(screen.getByText("Failed to load playlists")).toBeInTheDocument();
    });
  });

  it("shows pagination controls when total exceeds page size", async () => {
    const playlists = Array.from({ length: 50 }, (_, i) =>
      makePlaylistSummary({
        id: `019d0000-0000-7000-8000-${String(i + 1).padStart(12, "0")}`,
        name: `Playlist ${i + 1}`,
      }),
    );

    server.use(
      http.get("*/api/v1/playlists", () => {
        return HttpResponse.json(
          { data: playlists, total: 120, limit: 50, offset: 0 },
          { status: 200 },
        );
      }),
    );

    renderWithProviders(<Playlists />);

    await waitFor(() => {
      expect(screen.getAllByText("Playlist 1").length).toBeGreaterThan(0);
    });

    // Pagination controls should appear
    expect(screen.getByText(/1[–-]50 of 120/)).toBeInTheDocument();
    expect(screen.getByLabelText("Go to next page")).toBeInTheDocument();
    expect(screen.getByText("3")).toBeInTheDocument(); // page 3 link
  });

  it("hides pagination when all items fit on one page", async () => {
    server.use(
      http.get("*/api/v1/playlists", () => {
        return HttpResponse.json(
          {
            data: [
              makePlaylistSummary({
                id: "019d0000-0000-7000-8000-000000000001",
                name: "Only Playlist",
                description: null,
                track_count: 5,
                connector_links: [],
              }),
            ],
            total: 1,
            limit: 50,
            offset: 0,
          },
          { status: 200 },
        );
      }),
    );

    renderWithProviders(<Playlists />);

    await waitFor(() => {
      expect(screen.getAllByText("Only Playlist").length).toBeGreaterThan(0);
    });

    // No pagination controls
    expect(screen.queryByLabelText("Go to next page")).not.toBeInTheDocument();
  });
});

describe("Import on the Playlists page", () => {
  /** Give each service a playlist named after it. */
  function serveImportable() {
    server.use(
      http.get("*/api/v1/connectors/:service/playlists", ({ params }) =>
        HttpResponse.json({
          data: [makeConnectorPlaylistBrowse({ name: `On ${params.service}` })],
          from_cache: true,
          fetched_at: "2026-12-01T10:00:00Z",
        }),
      ),
    );
  }

  it("asks for the service where two can import", async () => {
    servePlaylists();
    serveImportable();
    serveConnectors(APPLE, SPOTIFY);
    renderAt("/playlists");

    await userEvent.click(
      await screen.findByRole("button", { name: "Import from…" }),
    );
    expect(
      screen.getAllByRole("menuitem").map((item) => item.textContent),
    ).toEqual(["Apple Music", "Spotify"]);

    await userEvent.click(screen.getByRole("menuitem", { name: "Spotify" }));
    expect(
      await screen.findByRole("heading", { name: "Import from Spotify" }),
    ).toBeInTheDocument();
    expect(await screen.findByText("On spotify")).toBeInTheDocument();
  });

  it("takes the only signed-in service without a question", async () => {
    servePlaylists();
    serveImportable();
    serveConnectors(makeConnectorMetadata({ name: "apple" }), SPOTIFY);
    renderAt("/playlists");

    await userEvent.click(
      await screen.findByRole("button", { name: "Import from Spotify" }),
    );
    expect(await screen.findByText("On spotify")).toBeInTheDocument();
  });
});
