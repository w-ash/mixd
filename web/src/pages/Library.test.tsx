import { fireEvent } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { Link } from "react-router";
import { describe, expect, it } from "vitest";

import { makeConnectorMetadata } from "#/test/factories";
import { server } from "#/test/setup";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
} from "#/test/test-utils";

import { Library } from "./Library";

function makeTracks(count: number) {
  return Array.from({ length: count }, (_, i) => ({
    id: i + 1,
    title: `Track ${i + 1}`,
    artists: [{ name: `Artist ${i + 1}` }],
    album: `Album ${i + 1}`,
    duration_ms: 210000 + i * 1000,
    isrc: null,
    connector_names: ["spotify"],
    is_liked: i % 2 === 0,
  }));
}

function overrideTracks(data: unknown[], total?: number) {
  server.use(
    http.get("*/api/v1/tracks", ({ request }) => {
      const isSkipped = asksForSkipped(request);
      return HttpResponse.json({
        data: isSkipped ? [] : data,
        total: isSkipped ? 0 : (total ?? data.length),
        limit: 50,
        offset: 0,
      });
    }),
  );
}

const asksForSkipped = (request: Request) =>
  new URL(request.url).searchParams.get("library") === "skipped";

const noTracks = () =>
  HttpResponse.json({ data: [], total: 0, limit: 50, offset: 0 });

/** A library of which `skipped` of the tracks that match were only skipped. */
function overrideLibrary(data: unknown[], skipped: number): URL[] {
  const seen: URL[] = [];
  server.use(
    http.get("*/api/v1/tracks", ({ request }) => {
      seen.push(new URL(request.url));
      const found = asksForSkipped(request)
        ? makeTracks(skipped).map((track) => ({ ...track, only_skipped: true }))
        : data;
      return HttpResponse.json({
        data: found,
        total: found.length,
        limit: 50,
        offset: 0,
      });
    }),
  );
  return seen;
}

describe("Library", () => {
  it("renders loading skeleton initially", () => {
    renderWithProviders(<Library />);
    const skeletons = document.querySelectorAll('[class*="shimmer"]');
    expect(skeletons.length).toBeGreaterThan(0);
  });

  it("renders track table when API returns data", async () => {
    overrideTracks(makeTracks(3));

    renderWithProviders(<Library />);

    await waitFor(() => {
      expect(screen.getAllByText("Track 1").length).toBeGreaterThan(0);
    });

    expect(screen.getAllByText("Track 2").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Track 3").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Artist 1").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Album 1").length).toBeGreaterThan(0);
  });

  it("links a track row's resolved artist credit to its artist page", async () => {
    overrideTracks([
      {
        ...makeTracks(1)[0],
        artists: [
          { name: "Radiohead", artist_id: "art-1" },
          { name: "Unresolved Guest" },
        ],
      },
    ]);

    renderWithProviders(<Library />);

    const link = await screen.findByRole("link", { name: "Radiohead" });
    expect(link).toHaveAttribute("href", "/artists/art-1");
    expect(
      screen.queryByRole("link", { name: "Unresolved Guest" }),
    ).not.toBeInTheDocument();
  });

  it("links a track row's album to its page, once the album has one", async () => {
    const [first, second] = makeTracks(2);
    overrideTracks([{ ...first, album_id: "alb-1" }, second]);

    renderWithProviders(<Library />);

    expect(
      await screen.findByRole("link", { name: "Album 1" }),
    ).toHaveAttribute("href", "/albums/alb-1");
    expect(screen.getByText("Album 2")).toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: "Album 2" }),
    ).not.toBeInTheDocument();
  });

  it("goes to a track's album from its menu, once the album has a page", async () => {
    const [first, second] = makeTracks(2);
    overrideTracks([{ ...first, album_id: "alb-1" }, second]);
    renderWithProviders(<Library />);

    await userEvent.click(
      await screen.findByRole("button", { name: "More actions for Track 1" }),
    );
    expect(
      await screen.findByRole("menuitem", { name: "Go to album" }),
    ).toHaveAttribute("href", "/albums/alb-1");
    await userEvent.keyboard("{Escape}");

    await userEvent.click(
      screen.getByRole("button", { name: "More actions for Track 2" }),
    );
    expect(
      await screen.findByRole("menuitem", { name: "Edit tags…" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("menuitem", { name: "Go to album" }),
    ).not.toBeInTheDocument();
  });

  it("renders empty state when no tracks exist", async () => {
    overrideTracks([]);
    // The copy names the services that the backend lists.
    server.use(
      http.get("*/api/v1/connectors", () =>
        HttpResponse.json(
          [
            makeConnectorMetadata({ name: "spotify" }),
            makeConnectorMetadata({ name: "lastfm" }),
          ],
          { status: 200 },
        ),
      ),
    );

    renderWithProviders(<Library />);

    await waitFor(() => {
      expect(screen.getByText("No tracks yet")).toBeInTheDocument();
    });

    expect(
      screen.getByText(/Import your music from Spotify or Last\.fm/),
    ).toBeInTheDocument();
  });

  it("empty state names browser_bridge connectors as import sources", async () => {
    // Apple Music connects via the MusicKit bridge, not OAuth — it must
    // still count as a connect-capable import source.
    overrideTracks([]);
    server.use(
      http.get("*/api/v1/connectors", () =>
        HttpResponse.json(
          [
            makeConnectorMetadata({ name: "apple_music" }),
            makeConnectorMetadata({ name: "musicbrainz" }),
          ],
          { status: 200 },
        ),
      ),
    );

    renderWithProviders(<Library />);

    await waitFor(() => {
      expect(screen.getByText("No tracks yet")).toBeInTheDocument();
    });

    expect(
      screen.getByText(/Import your music from Apple Music/),
    ).toBeInTheDocument();
  });

  it("renders error state when API fails", async () => {
    server.use(
      http.get("*/api/v1/tracks", () => {
        return HttpResponse.json(
          { error: { code: "INTERNAL_ERROR", message: "Server error" } },
          { status: 500 },
        );
      }),
    );

    renderWithProviders(<Library />);

    await waitFor(() => {
      expect(screen.getByText("Failed to load tracks")).toBeInTheDocument();
    });
  });

  it("shows pagination when total exceeds page size", async () => {
    overrideTracks(makeTracks(50), 120);

    renderWithProviders(<Library />);

    await waitFor(() => {
      expect(screen.getAllByText("Track 1").length).toBeGreaterThan(0);
    });

    expect(screen.getByText(/1[–-]50 of 120/)).toBeInTheDocument();
    expect(screen.getByLabelText("Go to next page")).toBeInTheDocument();
  });

  it("hides pagination when all items fit on one page", async () => {
    overrideTracks(makeTracks(3));

    renderWithProviders(<Library />);

    await waitFor(() => {
      expect(screen.getAllByText("Track 1").length).toBeGreaterThan(0);
    });

    expect(screen.queryByLabelText("Go to next page")).not.toBeInTheDocument();
  });

  // Regression: a cursor page comes back with `total: null` (the backend only
  // computes it on the first page). That used to collapse totalPages to 1 and
  // unmount TablePagination — page 2 rendered with no way back or forward.
  it("keeps pagination controls after paging to a cursor page reporting total: null", async () => {
    const user = userEvent.setup();
    server.use(
      http.get("*/api/v1/tracks", ({ request }) => {
        if (asksForSkipped(request)) return noTracks();
        const hasCursor = new URL(request.url).searchParams.has("cursor");
        return HttpResponse.json(
          {
            data: hasCursor ? makeTracks(50) : makeTracks(50),
            total: hasCursor ? null : 120,
            limit: 50,
            offset: hasCursor ? 50 : 0,
            next_cursor: hasCursor ? null : "cursor-1",
          },
          { status: 200 },
        );
      }),
    );

    renderWithProviders(<Library />);

    await waitFor(() => {
      expect(screen.getAllByText("Track 1").length).toBeGreaterThan(0);
    });
    await user.click(screen.getByLabelText("Go to next page"));

    await waitFor(() => {
      expect(screen.getByRole("link", { current: "page" })).toHaveTextContent(
        "2",
      );
    });
    expect(screen.getByLabelText("Go to next page")).toBeInTheDocument();
    expect(screen.getByText("51–100 of 120")).toBeInTheDocument();
    expect(screen.getByText("120 tracks across all services.")).toBeVisible();
    expect(
      screen.getByText("120 tracks match current filters."),
    ).toBeInTheDocument();
  });

  it("counts the whole library on a page opened directly", async () => {
    overrideTracks(makeTracks(50), 120);

    renderWithProviders(<Library />, {
      routerProps: { initialEntries: ["/library?page=2"] },
    });

    expect(await screen.findByText("51–100 of 120")).toBeInTheDocument();
    expect(screen.getByText("120 tracks across all services.")).toBeVisible();
  });

  it("shows no count from the old filters while the new ones load", async () => {
    let answer = () => {};
    const answered = new Promise<void>((resolve) => {
      answer = resolve;
    });
    server.use(
      http.get("*/api/v1/tracks", async ({ request }) => {
        if (asksForSkipped(request)) return noTracks();
        const isFiltered = new URL(request.url).searchParams.has("tag");
        if (isFiltered) await answered;
        return HttpResponse.json({
          data: makeTracks(50),
          total: isFiltered ? 60 : 120,
          limit: 50,
          offset: 0,
        });
      }),
    );
    renderWithProviders(
      <>
        <Library />
        <Link to="/library?tag=calm">Calm tracks</Link>
      </>,
      { routerProps: { initialEntries: ["/library"] } },
    );
    await screen.findByText("1–50 of 120");

    await userEvent.click(screen.getByRole("link", { name: "Calm tracks" }));

    await waitFor(() =>
      expect(screen.queryByText(/120/)).not.toBeInTheDocument(),
    );
    expect(screen.queryByText(/match current filters/)).not.toBeInTheDocument();

    answer();
    expect(await screen.findByText("1–50 of 60")).toBeInTheDocument();
    expect(screen.getByText("60 tracks across all services.")).toBeVisible();
  });

  it("displays duration formatted as m:ss", async () => {
    overrideTracks([
      {
        id: 1,
        title: "Duration Test",
        artists: [{ name: "Test" }],
        album: null,
        duration_ms: 195000, // 3:15
        isrc: null,
        connector_names: [],
        is_liked: false,
      },
    ]);

    renderWithProviders(<Library />);

    await waitFor(() => {
      expect(screen.getAllByText("Duration Test").length).toBeGreaterThan(0);
    });

    expect(screen.getAllByText("3:15").length).toBeGreaterThan(0);
  });

  it("shows liked heart icon for liked tracks", async () => {
    overrideTracks([
      {
        id: 1,
        title: "Liked Track",
        artists: [{ name: "A" }],
        album: null,
        duration_ms: null,
        isrc: null,
        connector_names: [],
        is_liked: true,
      },
    ]);

    renderWithProviders(<Library />);

    await waitFor(() => {
      expect(screen.getAllByText("Liked Track").length).toBeGreaterThan(0);
    });

    expect(screen.getAllByLabelText("Liked").length).toBeGreaterThan(0);
  });

  it("says how many songs were only skipped, and opens that view", async () => {
    const seen = overrideLibrary(makeTracks(1), 2);
    renderWithProviders(<Library />, {
      routerProps: { initialEntries: ["/library?q=track&min_plays=3&page=2"] },
    });

    await userEvent.click(
      await screen.findByRole("link", { name: "2 only skipped" }),
    );

    // The link keeps the search. A song with no counted play has no minimum.
    expect(
      await screen.findByText(/^2 tracks you have only skipped\./),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: /only skipped$/ }),
    ).not.toBeInTheDocument();
    const { searchParams } = seen.at(-1) ?? new URL("http://none");
    expect(searchParams.get("library")).toBe("skipped");
    expect(searchParams.get("q")).toBe("track");
    expect(searchParams.has("min_plays")).toBe(false);
    expect(searchParams.get("offset")).toBe("0");
    expect(
      screen.getByRole("button", { name: /Only skipped/ }),
    ).toBeInTheDocument();
  });

  it("leaves the skipped songs out of the header when there are none", async () => {
    overrideLibrary(makeTracks(3), 0);
    renderWithProviders(<Library />);

    expect(
      await screen.findByText("3 tracks across all services."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/only skipped/)).not.toBeInTheDocument();
  });

  it("offers the skipped songs when a search finds nothing else", async () => {
    overrideLibrary([], 1);
    renderWithProviders(<Library />, {
      routerProps: { initialEntries: ["/library?q=elevator"] },
    });

    await userEvent.click(
      await screen.findByRole("link", { name: "Show only skipped" }),
    );

    expect((await screen.findAllByText("Track 1")).length).toBeGreaterThan(0);
  });

  it("displays track count in header", async () => {
    overrideTracks(makeTracks(5), 5);

    renderWithProviders(<Library />);

    await waitFor(() => {
      expect(
        screen.getByText("5 tracks across all services."),
      ).toBeInTheDocument();
    });
  });

  it("sends the clicked column sort as ?sort=", async () => {
    const user = userEvent.setup();
    const sorts: (string | null)[] = [];
    server.use(
      http.get("*/api/v1/tracks", ({ request }) => {
        sorts.push(new URL(request.url).searchParams.get("sort"));
        return HttpResponse.json(
          { data: makeTracks(1), total: 1, limit: 50, offset: 0 },
          { status: 200 },
        );
      }),
    );

    renderWithProviders(<Library />);
    await screen.findAllByText("Track 1");

    // A header that is not the active sort offers ascending first.
    await user.click(
      screen.getByRole("button", { name: "Sort by Title ascending" }),
    );
    await waitFor(() => expect(sorts.at(-1)).toBe("title_asc"));

    await user.click(
      screen.getByRole("button", { name: "Sort by Duration ascending" }),
    );
    await waitFor(() => expect(sorts.at(-1)).toBe("duration_asc"));

    // Clicking the now-active header flips the direction.
    await user.click(
      screen.getByRole("button", { name: "Sort by Duration descending" }),
    );
    await waitFor(() => expect(sorts.at(-1)).toBe("duration_desc"));
  });

  // Artist stays a column but stops being a sort: `artists_text` is a joined
  // display string, so ordering by it sorts by "Bowie, Eno" rather than by
  // artist. It returns with first-class artists (v0.12.1).
  it("renders Artist as a column but not a sort", async () => {
    overrideTracks(makeTracks(1));

    renderWithProviders(<Library />);

    await waitFor(() => {
      expect(screen.getAllByText("Track 1").length).toBeGreaterThan(0);
    });

    expect(screen.getAllByText("Artist").length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: /Sort by Artist/ })).toBeNull();
  });

  it("requests most-recently-played sort by default", async () => {
    let sortParam: string | null = null;
    server.use(
      http.get("*/api/v1/tracks", ({ request }) => {
        sortParam = new URL(request.url).searchParams.get("sort");
        return HttpResponse.json(
          { data: [], total: 0, limit: 50, offset: 0 },
          { status: 200 },
        );
      }),
    );

    renderWithProviders(<Library />);

    await waitFor(() => {
      expect(sortParam).toBe("last_played_desc");
    });
  });

  it("renders play count and last-played columns with values", async () => {
    const [track] = makeTracks(1);
    overrideTracks([
      {
        ...track,
        total_plays: 47,
        last_played: new Date(Date.now() - 3 * 3_600_000).toISOString(),
      },
    ]);

    renderWithProviders(<Library />);

    await waitFor(() => {
      expect(screen.getAllByText("Track 1").length).toBeGreaterThan(0);
    });

    expect(screen.getAllByText("47").length).toBeGreaterThan(0);
    expect(screen.getAllByText("3h ago").length).toBeGreaterThan(0);
    expect(
      screen.getByRole("button", { name: /Sort by Plays/ }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /Sort by Last Played/ }),
    ).toBeInTheDocument();
  });

  it("shows an em-dash for never-played tracks", async () => {
    overrideTracks([
      { ...makeTracks(1)[0], total_plays: 0, last_played: null },
    ]);

    renderWithProviders(<Library />);

    await waitFor(() => {
      expect(screen.getAllByText("Track 1").length).toBeGreaterThan(0);
    });

    expect(screen.getAllByText("—").length).toBeGreaterThan(0);
  });

  // Regression: min_plays and never_played were written by two back-to-back
  // setFilter calls. The second rebuilt from the pre-navigation params, so the
  // min_plays write was discarded and the filter did nothing at all.
  it("sends the edited minimum play count to the API", async () => {
    const requests: string[] = [];
    server.use(
      http.get("*/api/v1/tracks", ({ request }) => {
        requests.push(request.url);
        return HttpResponse.json(
          { data: [], total: 0, limit: 50, offset: 0 },
          { status: 200 },
        );
      }),
    );

    // Starting with a play filter set means the panel renders expanded.
    renderWithProviders(<Library />, {
      routerProps: { initialEntries: ["/library?min_plays=10"] },
    });

    const minInput = await screen.findByLabelText("Minimum play count");
    fireEvent.change(minInput, { target: { value: "25" } });

    await waitFor(() => {
      const last = new URL(requests[requests.length - 1]);
      expect(last.searchParams.get("min_plays")).toBe("25");
    });
  });

  it("clearing the minimum drops min_plays without stranding never_played", async () => {
    const requests: string[] = [];
    server.use(
      http.get("*/api/v1/tracks", ({ request }) => {
        requests.push(request.url);
        return HttpResponse.json(
          { data: [], total: 0, limit: 50, offset: 0 },
          { status: 200 },
        );
      }),
    );

    renderWithProviders(<Library />, {
      routerProps: {
        initialEntries: ["/library?min_plays=10&never_played=true"],
      },
    });

    const minInput = await screen.findByLabelText("Minimum play count");
    fireEvent.change(minInput, { target: { value: "" } });

    await waitFor(() => {
      const last = new URL(requests[requests.length - 1]);
      expect(last.searchParams.get("min_plays")).toBeNull();
      expect(last.searchParams.get("never_played")).toBeNull();
    });
  });
});

describe("Library — selection", () => {
  it("select-all raises the bulk bar, and Clear drops it", async () => {
    overrideTracks(makeTracks(3));
    const user = userEvent.setup();
    renderWithProviders(<Library />);

    await screen.findAllByText("Track 1");
    await user.click(
      screen.getByRole("checkbox", { name: "Select all rows on this page" }),
    );

    expect(await screen.findByText("3 selected")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Clear selection" }));
    expect(screen.queryByText("3 selected")).not.toBeInTheDocument();
  });

  it("clears the selection when a filter is written", async () => {
    // Acting on rows the user can no longer see would be a silent bulk edit.
    overrideTracks(makeTracks(3));
    const user = userEvent.setup();
    renderWithProviders(<Library />);

    await screen.findAllByText("Track 1");
    await user.click(
      screen.getByRole("checkbox", { name: "Select all rows on this page" }),
    );
    await screen.findByText("3 selected");

    await user.type(screen.getByLabelText("Search tracks"), "bo");

    await waitFor(() =>
      expect(screen.queryByText("3 selected")).not.toBeInTheDocument(),
    );
  });
});

describe("Library — filter panel disclosure", () => {
  it("starts open when the URL already carries a filter", async () => {
    overrideTracks(makeTracks(1));
    renderWithProviders(<Library />, {
      routerProps: { initialEntries: ["/library?preference=star"] },
    });

    await waitFor(() =>
      expect(document.querySelector("#library-filter-panel")).toHaveAttribute(
        "data-state",
        "open",
      ),
    );
  });

  it("stays closed on the only-skipped view, whose list it would cover on a phone", async () => {
    overrideLibrary([], 1);
    renderWithProviders(<Library />, {
      routerProps: { initialEntries: ["/library"] },
    });

    await userEvent.click(
      await screen.findByRole("link", { name: "1 only skipped" }),
    );

    expect((await screen.findAllByText("Track 1")).length).toBeGreaterThan(0);
    expect(document.querySelector("#library-filter-panel")).toHaveAttribute(
      "data-state",
      "closed",
    );
  });

  it("starts closed with no filters and follows the toggle", async () => {
    overrideTracks(makeTracks(1));
    const user = userEvent.setup();
    renderWithProviders(<Library />);

    const panel = document.querySelector("#library-filter-panel");
    expect(panel).toHaveAttribute("data-state", "closed");

    await user.click(screen.getByRole("button", { name: /Filters/ }));
    expect(panel).toHaveAttribute("data-state", "open");
  });

  it("re-opens when a filter becomes active after a collapse", async () => {
    // A filter added while the panel is down would otherwise land out of sight.
    overrideTracks(makeTracks(1));
    const user = userEvent.setup();
    renderWithProviders(<Library />, {
      routerProps: { initialEntries: ["/library?preference=star"] },
    });

    const panel = document.querySelector("#library-filter-panel");
    await waitFor(() => expect(panel).toHaveAttribute("data-state", "open"));

    await user.click(screen.getByRole("button", { name: /Filters/ }));
    expect(panel).toHaveAttribute("data-state", "closed");

    // The panel stays mounted while collapsed, so a second filter can still be
    // written to the URL from it.
    fireEvent.change(screen.getByLabelText("Minimum play count"), {
      target: { value: "5" },
    });
    await waitFor(() => expect(panel).toHaveAttribute("data-state", "open"));
  });

  it("stays open when the last filter is cleared from inside it", async () => {
    // Collapsing under the pointer as the count hits zero steals the control the
    // user is still working.
    overrideTracks(makeTracks(1));
    renderWithProviders(<Library />, {
      routerProps: { initialEntries: ["/library?min_plays=10"] },
    });

    const panel = document.querySelector("#library-filter-panel");
    await waitFor(() => expect(panel).toHaveAttribute("data-state", "open"));

    fireEvent.change(await screen.findByLabelText("Minimum play count"), {
      target: { value: "" },
    });

    await waitFor(() =>
      expect(screen.getByLabelText("Minimum play count")).toHaveValue(null),
    );
    expect(panel).toHaveAttribute("data-state", "open");
  });

  it("keeps a collapse through a URL write that adds no filter", async () => {
    // Search and sort write the URL too; neither is a filter becoming active,
    // so neither may re-open a panel the user put away.
    overrideTracks(makeTracks(1));
    const user = userEvent.setup();
    renderWithProviders(<Library />, {
      routerProps: { initialEntries: ["/library?preference=star"] },
    });

    const panel = document.querySelector("#library-filter-panel");
    await waitFor(() => expect(panel).toHaveAttribute("data-state", "open"));

    await user.click(screen.getByRole("button", { name: /Filters/ }));
    expect(panel).toHaveAttribute("data-state", "closed");

    await user.type(screen.getByLabelText("Search tracks"), "bo");
    await waitFor(() =>
      expect(screen.getByLabelText("Search tracks")).toHaveValue("bo"),
    );
    expect(panel).toHaveAttribute("data-state", "closed");
  });

  it("never auto-closes a panel the user opened", async () => {
    overrideTracks(makeTracks(1));
    const user = userEvent.setup();
    renderWithProviders(<Library />);

    const panel = document.querySelector("#library-filter-panel");
    await user.click(screen.getByRole("button", { name: /Filters/ }));
    expect(panel).toHaveAttribute("data-state", "open");

    await user.type(screen.getByLabelText("Search tracks"), "bo");
    await waitFor(() =>
      expect(screen.getByLabelText("Search tracks")).toHaveValue("bo"),
    );
    expect(panel).toHaveAttribute("data-state", "open");
  });
});

describe("Library — Save as Workflow dialog", () => {
  it("starts from an empty form each time it opens", async () => {
    overrideTracks(makeTracks(1));
    const user = userEvent.setup();
    renderWithProviders(<Library />, {
      routerProps: { initialEntries: ["/library?preference=star"] },
    });

    const open = screen.getByRole("button", { name: /Save as Workflow/ });
    await user.click(open);
    await user.type(await screen.findByLabelText("Name"), "Draft");
    await user.click(screen.getByRole("button", { name: "Cancel" }));

    await user.click(open);
    expect(await screen.findByLabelText("Name")).toHaveValue("");
  });
});
