import { act, fireEvent } from "@testing-library/react";
import { delay, HttpResponse, http } from "msw";
import { Route, Routes } from "react-router";
import { afterEach, describe, expect, it, onTestFinished, vi } from "vitest";

import type { ArtistSummarySchema } from "#/api/generated/model/artistSummarySchema";
import type { SameNameSchema } from "#/api/generated/model/sameNameSchema";
import { BackLink } from "#/components/shared/BackLink";
import { Toaster } from "#/components/ui/sonner";
import { makeArtistSummary } from "#/test/factories";
import { server } from "#/test/setup";
import {
  createTestQueryClient,
  renderWithProviders,
  screen,
  stubNarrowContainer,
  userEvent,
  waitFor,
  within,
} from "#/test/test-utils";

import { Artists } from "./Artists";

// `resetHandlers` does not unsubscribe request listeners — without this a
// capture from one test keeps recording during the next.
afterEach(() => {
  server.events.removeAllListeners();
  vi.useRealTimers();
});

/** Every `GET /artists` request the component made, newest last. */
function captureRequests() {
  const urls: URL[] = [];
  server.events.on("request:start", ({ request }) => {
    const url = new URL(request.url);
    if (url.pathname === "/api/v1/artists") urls.push(url);
  });
  return urls;
}

function overrideArtists(data: unknown[], total?: number) {
  server.use(
    http.get("*/api/v1/artists", () =>
      HttpResponse.json(
        { data, total: total ?? data.length, limit: 50, offset: 0 },
        { status: 200 },
      ),
    ),
  );
}

const ARTISTS = [
  makeArtistSummary({
    id: "artist-1",
    name: "Brian Eno",
    track_count: 42,
    play_count: 1234,
    connectors: ["spotify", "lastfm"],
  }),
  makeArtistSummary({
    id: "artist-2",
    name: "David Bowie",
    track_count: 17,
    is_favorited: true,
  }),
];

describe("Artists", () => {
  it("fills in what is being looked up", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const page = (artist: ArtistSummarySchema, details_pending: boolean) =>
      http.get("*/api/v1/artists", () =>
        HttpResponse.json({
          data: [artist],
          total: 1,
          limit: 50,
          offset: 0,
          details_pending,
        }),
      );
    server.use(page(ARTISTS[1], true));
    renderWithProviders(<Artists />);
    await screen.findByText("David Bowie");

    // The icon has no name of its own in this column.
    expect(document.querySelector(".text-musicbrainz")).toBeNull();
    server.use(page({ ...ARTISTS[1], connectors: ["musicbrainz"] }, false));
    await act(() => vi.advanceTimersByTimeAsync(3_000));

    await waitFor(() =>
      expect(document.querySelector(".text-musicbrainz")).not.toBeNull(),
    );
  });

  it("renders a row per artist with track counts and sources", async () => {
    overrideArtists(ARTISTS);

    renderWithProviders(<Artists />);

    await waitFor(() => {
      expect(screen.getByText("Brian Eno")).toBeInTheDocument();
    });

    expect(screen.getByText("David Bowie")).toBeInTheDocument();
    expect(screen.getByText("42")).toBeInTheDocument();
    expect(screen.getByText("17")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Brian Eno" })).toHaveAttribute(
      "href",
      "/artists/artist-1",
    );
    // The favorited artist's heart advertises the action it will perform.
    expect(
      screen.getByRole("button", { name: "Unfavorite David Bowie" }),
    ).toHaveAttribute("aria-pressed", "true");
  });

  it("lists most plays first, in a Plays column with a dash for none", async () => {
    const requests = captureRequests();
    overrideArtists(ARTISTS);

    renderWithProviders(<Artists />);

    const table = within(await screen.findByRole("table"));
    expect(requests.at(-1)?.searchParams.get("sort")).toBe("play_count_desc");
    expect(table.getByRole("columnheader", { name: /Plays/ })).toHaveAttribute(
      "aria-sort",
      "descending",
    );
    const cell = (artist: RegExp) =>
      within(table.getByRole("row", { name: artist }));
    expect(cell(/Brian Eno/).getByText("1,234")).toBeVisible();
    expect(cell(/David Bowie/).getByText("—")).toBeVisible();
  });

  it("shows plays on the card of an artist that has some", async () => {
    stubNarrowContainer();
    onTestFinished(() => void vi.unstubAllGlobals());
    overrideArtists(ARTISTS);

    renderWithProviders(<Artists />);

    expect(await screen.findByText("1,234 plays")).toBeVisible();
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.queryByText("0 plays")).toBeNull();
  });

  it("offers most and fewest plays at the top of the sort menu", async () => {
    overrideArtists(ARTISTS);
    const requests = captureRequests();
    renderWithProviders(<Artists />);
    await screen.findByText("Brian Eno");

    const menu = screen.getByRole("combobox", { name: "Sort artists" });
    expect(menu).toHaveTextContent("Most plays");
    await userEvent.click(menu);
    expect(
      screen.getAllByRole("option").map((option) => option.textContent),
    ).toEqual([
      "Most plays",
      "Fewest plays",
      "Name A–Z",
      "Name Z–A",
      "Most tracks",
      "Fewest tracks",
      "Latest favorite",
    ]);
    await userEvent.click(screen.getByRole("option", { name: "Fewest plays" }));

    await waitFor(() =>
      expect(requests.at(-1)?.searchParams.get("sort")).toBe("play_count_asc"),
    );
  });

  it("sends the typed search as ?search=", async () => {
    const user = userEvent.setup();
    const requests = captureRequests();
    overrideArtists(ARTISTS);

    renderWithProviders(<Artists />);
    await waitFor(() => expect(screen.getByText("Brian Eno")).toBeVisible());

    await user.type(screen.getByLabelText("Search artists"), "eno");

    await waitFor(() => {
      expect(requests.at(-1)?.searchParams.get("search")).toBe("eno");
    });
  });

  it("sends favorites_only when the scope switches to Favorites", async () => {
    const user = userEvent.setup();
    const requests = captureRequests();
    overrideArtists(ARTISTS);

    renderWithProviders(<Artists />);
    await waitFor(() => expect(screen.getByText("Brian Eno")).toBeVisible());

    await user.click(screen.getByRole("radio", { name: "Favorites" }));

    await waitFor(() => {
      expect(requests.at(-1)?.searchParams.get("favorites_only")).toBe("true");
    });
  });

  it("finds the shared names to decide on, by name", async () => {
    const requests = captureRequests();
    overrideArtists(ARTISTS);
    renderWithProviders(<Artists />);
    await screen.findByText("Brian Eno");

    await userEvent.click(screen.getByRole("radio", { name: "Same name" }));

    await waitFor(() =>
      expect(Object.fromEntries(requests.at(-1)?.searchParams ?? [])).toEqual({
        same_name: "true",
        sort: "name_asc",
        limit: "50",
        offset: "0",
      }),
    );
  });

  it("says when no shared name is left, and leads back to all artists", async () => {
    overrideArtists([]);
    renderWithProviders(<Artists />, {
      routerProps: { initialEntries: ["/artists?same_name=1"] },
    });
    await screen.findByText("No shared names to check");

    await userEvent.click(
      screen.getByRole("button", { name: "Show all artists" }),
    );

    expect(await screen.findByText("No artists yet")).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "All" })).toBeChecked();
  });

  describe.each(["table", "cards"])("shared names in the %s", (layout) => {
    it("have a line that tells them apart, and other names have none", async () => {
      if (layout === "cards") {
        stubNarrowContainer();
        onTestFinished(() => void vi.unstubAllGlobals());
      }
      const withName = (id: string, same_name: SameNameSchema | null) =>
        makeArtistSummary({ id, name: "Meridian", same_name });
      overrideArtists([
        ARTISTS[0],
        withName("duo", {
          disambiguation: "ambient duo from Bergen",
          example_title: "Low Sun",
        }),
        withName("stray", { disambiguation: null, example_title: "Slow Tide" }),
        withName("favorite", { disambiguation: null, example_title: null }),
      ]);

      renderWithProviders(<Artists />);

      const row = layout === "cards" ? "article" : "row";
      const lineOf = (link: HTMLElement) =>
        within(
          link.closest(row === "row" ? "tr" : "article") as HTMLElement,
        ).queryByTitle(/ambient|Credited/)?.textContent;
      const links = await screen.findAllByRole("link", {
        name: /^(Brian Eno|Meridian)$/,
      });
      expect(links.map(lineOf)).toEqual([
        undefined,
        "ambient duo from Bergen",
        "Credited on Slow Tide",
        undefined,
      ]);
    });
  });

  it("keeps a search that the user has just typed when a filter changes", async () => {
    const requests = captureRequests();
    overrideArtists(ARTISTS);
    renderWithProviders(<Artists />);
    await screen.findByText("Brian Eno");

    fireEvent.change(screen.getByLabelText("Search artists"), {
      target: { value: "eno" },
    });
    // One batch, so the router has not shown the first write before the second.
    act(() => {
      fireEvent.blur(screen.getByLabelText("Search artists"));
      fireEvent.click(screen.getByRole("radio", { name: "Favorites" }));
    });

    await waitFor(() =>
      expect(Object.fromEntries(requests.at(-1)?.searchParams ?? [])).toEqual({
        search: "eno",
        favorites_only: "true",
        sort: "play_count_desc",
        limit: "50",
        offset: "0",
      }),
    );
    expect(screen.getByLabelText("Search artists")).toHaveValue("eno");
  });

  it("sends the column sort as ?sort=", async () => {
    const user = userEvent.setup();
    const requests = captureRequests();
    overrideArtists(ARTISTS);

    renderWithProviders(<Artists />);
    await waitFor(() => expect(screen.getByText("Brian Eno")).toBeVisible());

    // A header that is not the active sort offers ascending first.
    await user.click(
      screen.getByRole("button", { name: /Sort by Tracks ascending/ }),
    );

    await waitFor(() => {
      expect(requests.at(-1)?.searchParams.get("sort")).toBe("track_count_asc");
    });

    // Clicking the now-active header flips the direction.
    await user.click(
      screen.getByRole("button", { name: /Sort by Tracks descending/ }),
    );

    await waitFor(() => {
      expect(requests.at(-1)?.searchParams.get("sort")).toBe(
        "track_count_desc",
      );
    });
  });

  it("flips the list heart before the server answers, then unfavorites", async () => {
    const user = userEvent.setup();
    const calls: string[] = [];
    // Stateful backend: the refetch that follows each write has to agree with
    // the optimistic flip, or the heart snaps back and the test lies.
    const favorited = new Set<string>();
    server.use(
      http.get("*/api/v1/artists", () =>
        HttpResponse.json(
          {
            data: ARTISTS.map((artist) => ({
              ...artist,
              is_favorited: favorited.has(artist.id),
            })),
            total: ARTISTS.length,
            limit: 50,
            offset: 0,
          },
          { status: 200 },
        ),
      ),
      http.post("*/api/v1/artists/:id/favorite", async ({ params }) => {
        await delay(150);
        calls.push(`POST ${params.id}`);
        favorited.add(String(params.id));
        return HttpResponse.json({ id: params.id, is_favorited: true });
      }),
      http.delete("*/api/v1/artists/:id/favorite", ({ params }) => {
        calls.push(`DELETE ${params.id}`);
        favorited.delete(String(params.id));
        return new HttpResponse(null, { status: 204 });
      }),
    );

    renderWithProviders(<Artists />);
    await waitFor(() => expect(screen.getByText("Brian Eno")).toBeVisible());

    await user.click(
      screen.getByRole("button", { name: "Favorite Brian Eno" }),
    );

    // Found while the POST is still in flight: the cached list row flipped,
    // not a refetch after the write.
    const pressed = await screen.findByRole("button", {
      name: "Unfavorite Brian Eno",
    });
    expect(pressed).toHaveAttribute("aria-pressed", "true");
    expect(calls).toEqual([]);
    // Only the clicked row flips.
    expect(
      screen.getByRole("button", { name: "Favorite David Bowie" }),
    ).toHaveAttribute("aria-pressed", "false");
    await waitFor(() => expect(calls).toEqual(["POST artist-1"]));

    await user.click(pressed);

    await waitFor(() =>
      expect(calls).toEqual(["POST artist-1", "DELETE artist-1"]),
    );
    expect(
      await screen.findByRole("button", { name: "Favorite Brian Eno" }),
    ).toBeVisible();
  });

  it("rolls the heart back when the favorite request fails", async () => {
    const user = userEvent.setup();
    overrideArtists(ARTISTS);
    server.use(
      http.post("*/api/v1/artists/:id/favorite", () =>
        HttpResponse.json(
          { error: { code: "INTERNAL_ERROR", message: "nope" } },
          { status: 500 },
        ),
      ),
    );

    renderWithProviders(<Artists />);
    await waitFor(() => expect(screen.getByText("Brian Eno")).toBeVisible());

    await user.click(
      screen.getByRole("button", { name: "Favorite Brian Eno" }),
    );

    expect(
      await screen.findByRole("button", { name: "Favorite Brian Eno" }),
    ).toHaveAttribute("aria-pressed", "false");
  });

  it("rolls the heart back, and says so, when the unfavorite request fails", async () => {
    const user = userEvent.setup();
    overrideArtists(ARTISTS);
    server.use(
      http.delete("*/api/v1/artists/:id/favorite", () =>
        HttpResponse.json(
          { error: { code: "INTERNAL_ERROR", message: "nope" } },
          { status: 500 },
        ),
      ),
    );
    renderWithProviders(
      <>
        <Artists />
        <Toaster />
      </>,
    );

    await user.click(
      await screen.findByRole("button", { name: "Unfavorite David Bowie" }),
    );

    expect(
      await screen.findByText("Failed to remove favorite"),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Unfavorite David Bowie" }),
    ).toHaveAttribute("aria-pressed", "true");
  });

  it("takes an artist out of Favorites once it is unfavorited", async () => {
    const user = userEvent.setup();
    let favorites = ARTISTS.map((artist) => ({
      ...artist,
      is_favorited: true,
    }));
    server.use(
      http.get("*/api/v1/artists", () =>
        HttpResponse.json({
          data: favorites,
          total: favorites.length,
          limit: 50,
          offset: 0,
        }),
      ),
      http.delete("*/api/v1/artists/:id/favorite", ({ params }) => {
        favorites = favorites.filter(({ id }) => id !== params.id);
        return new HttpResponse(null, { status: 204 });
      }),
    );
    renderWithProviders(<Artists />, {
      routerProps: { initialEntries: ["/artists?favorites=1"] },
    });

    await user.click(
      await screen.findByRole("button", { name: "Unfavorite Brian Eno" }),
    );

    await waitFor(() =>
      expect(screen.queryByText("Brian Eno")).not.toBeInTheDocument(),
    );
    expect(screen.getByText("David Bowie")).toBeInTheDocument();
  });

  it("points an empty library at the Import Center", async () => {
    overrideArtists([]);

    renderWithProviders(<Artists />);

    await waitFor(() => {
      expect(screen.getByText("No artists yet")).toBeInTheDocument();
    });
    expect(screen.getByRole("link", { name: "Import Music" })).toHaveAttribute(
      "href",
      "/settings/sync",
    );
  });

  it("distinguishes an empty favorites filter from an empty library", async () => {
    overrideArtists([]);

    renderWithProviders(<Artists />, {
      routerProps: { initialEntries: ["/artists?favorites=1"] },
    });

    await waitFor(() => {
      expect(screen.getByText("No favorite artists yet")).toBeInTheDocument();
    });
    expect(screen.queryByText("No artists yet")).not.toBeInTheDocument();
  });

  // Regression: a cursor page comes back with `total: null` (the backend only
  // computes it on the first page). That used to collapse totalPages to 1 and
  // unmount TablePagination — page 2 rendered with no way back or forward.
  it("keeps pagination controls after paging to a cursor page reporting total: null", async () => {
    const user = userEvent.setup();
    const page1 = Array.from({ length: 50 }, (_, i) =>
      makeArtistSummary({ id: `artist-${i + 1}`, name: `Artist ${i + 1}` }),
    );
    server.use(
      http.get("*/api/v1/artists", ({ request }) => {
        const hasCursor = new URL(request.url).searchParams.has("cursor");
        return HttpResponse.json(
          {
            data: page1,
            total: hasCursor ? null : 120,
            limit: 50,
            offset: hasCursor ? 50 : 0,
            next_cursor: hasCursor ? null : "cursor-1",
          },
          { status: 200 },
        );
      }),
    );

    renderWithProviders(<Artists />);

    await waitFor(() => expect(screen.getByText("Artist 1")).toBeVisible());
    await user.click(screen.getByLabelText("Go to next page"));

    await waitFor(() => {
      expect(screen.getByRole("link", { current: "page" })).toHaveTextContent(
        "2",
      );
    });
    expect(screen.getByLabelText("Go to next page")).toBeInTheDocument();
    expect(screen.getByText("51–100 of 120")).toBeInTheDocument();
    expect(screen.getByText("120 artists across all services.")).toBeVisible();
    expect(
      screen.getByText("120 artists match current filters."),
    ).toBeInTheDocument();
  });

  it("sorts from the menu that a card list has in place of headers", async () => {
    overrideArtists(ARTISTS);
    const requests = captureRequests();
    renderWithProviders(<Artists />);
    await screen.findByText("Brian Eno");

    await userEvent.click(
      screen.getByRole("combobox", { name: "Sort artists" }),
    );
    await userEvent.click(
      screen.getByRole("option", { name: "Latest favorite" }),
    );

    await waitFor(() =>
      expect(requests.at(-1)?.searchParams.get("sort")).toBe(
        "favorited_at_desc",
      ),
    );
  });

  it("renders an error state when the list fails", async () => {
    server.use(
      http.get("*/api/v1/artists", () =>
        HttpResponse.json(
          { error: { code: "INTERNAL_ERROR", message: "Server error" } },
          { status: 500 },
        ),
      ),
    );

    renderWithProviders(<Artists />);

    await waitFor(() => {
      expect(screen.getByText("Failed to load artists")).toBeInTheDocument();
    });
  });

  it("keeps the loaded rows on screen when a background refresh fails", async () => {
    overrideArtists(ARTISTS);
    const queryClient = createTestQueryClient();
    renderWithProviders(<Artists />, { queryClient });
    await screen.findByText("Brian Eno");

    server.use(
      http.get("*/api/v1/artists", () =>
        HttpResponse.json(
          { error: { code: "INTERNAL_ERROR", message: "Server error" } },
          { status: 500 },
        ),
      ),
    );
    await act(() => queryClient.refetchQueries());

    expect(
      queryClient
        .getQueryCache()
        .find({ queryKey: ["/api/v1/artists"], exact: false })?.state.status,
    ).toBe("error");
    expect(screen.getByText("Brian Eno")).toBeInTheDocument();
    expect(
      screen.queryByText("Failed to load artists"),
    ).not.toBeInTheDocument();
  });

  it("gives an artist's page the way back to the filtered list", async () => {
    overrideArtists(ARTISTS);
    renderWithProviders(
      <Routes>
        <Route path="/artists" element={<Artists />} />
        <Route
          path="/artists/:id"
          element={<BackLink to="/artists">Artists</BackLink>}
        />
      </Routes>,
      { routerProps: { initialEntries: ["/artists?q=brian&favorites=1"] } },
    );

    await userEvent.click(
      await screen.findByRole("link", { name: "Brian Eno" }),
    );
    await userEvent.click(screen.getByRole("link", { name: "Artists" }));

    expect(await screen.findByLabelText("Search artists")).toHaveValue("brian");
    expect(screen.getByRole("radio", { name: "Favorites" })).toBeChecked();
  });
});
