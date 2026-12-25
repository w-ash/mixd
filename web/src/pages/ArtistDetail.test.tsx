import { act } from "@testing-library/react";
import { delay, HttpResponse, http } from "msw";
import { Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Toaster } from "#/components/ui/sonner";
import { makeAlbumSummary, makeLibraryTrack } from "#/test/factories";
import { server } from "#/test/setup";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
} from "#/test/test-utils";

import { ArtistDetail } from "./ArtistDetail";

const ARTIST_ID = "11111111-1111-1111-1111-111111111111";

const mockArtist = {
  id: ARTIST_ID,
  name: "Radiohead",
  mbid: "a74b1b7f-71a5-4011-9441-d0b5e4122711",
  kind: "group",
  track_count: 42,
  play_count: 1234,
  is_favorited: false,
  connectors: ["spotify", "lastfm"],
  connector_mappings: [
    {
      connector_name: "spotify",
      connector_artist_identifier: "4Z8W4fKeB5YxbusRsdQVPb",
      name: "Radiohead",
      is_primary: true,
      match_method: "mbid",
      confidence: 100,
      external_url: "https://open.spotify.com/artist/4Z8W4fKeB5YxbusRsdQVPb",
    },
    {
      connector_name: "lastfm",
      connector_artist_identifier: "Radiohead",
      name: "Radiohead",
      is_primary: false,
      match_method: "artist_title",
      confidence: 80,
      external_url: null,
    },
  ],
  related: [] as unknown[],
};

function overrideArtist(data: Record<string, unknown>, status = 200) {
  server.use(
    http.get("*/api/v1/artists/:artistId", () =>
      HttpResponse.json(data, { status }),
    ),
  );
}

/** Capture the query the tracks section fires, and answer it. */
function overrideTracks(tracks: unknown[] = [], seen: URL[] = []) {
  server.use(
    http.get("*/api/v1/tracks", ({ request }) => {
      seen.push(new URL(request.url));
      return HttpResponse.json(
        { data: tracks, total: tracks.length, limit: 25, offset: 0 },
        { status: 200 },
      );
    }),
  );
  return seen;
}

/**
 * Answer the tracks of an artist with none in the library, and two pages
 * outside it. Returns each request, newest last.
 */
function overrideOutsideLibrary() {
  const seen: URL[] = [];
  server.use(
    http.get("*/api/v1/tracks", ({ request }) => {
      const url = new URL(request.url);
      seen.push(url);
      const isOutside = url.searchParams.get("library") === "out";
      const hasCursor = url.searchParams.has("cursor");
      const offset = Number(url.searchParams.get("offset"));
      const title = offset > 0 ? "Lift" : "Creep";
      return HttpResponse.json({
        data: isOutside
          ? [makeLibraryTrack({ title, outside_library: true })]
          : [],
        total: hasCursor ? null : isOutside ? 26 : 0,
        limit: 25,
        offset,
        next_cursor: isOutside && offset === 0 ? "second" : null,
      });
    }),
  );
  return seen;
}

/** Answer the albums section, and capture the queries it fires. */
function overrideAlbums(albums: unknown[] = [], total = albums.length) {
  const seen: URL[] = [];
  server.use(
    http.get("*/api/v1/albums", ({ request }) => {
      seen.push(new URL(request.url));
      return HttpResponse.json({ data: albums, total, limit: 6, offset: 0 });
    }),
  );
  return seen;
}

afterEach(() => void vi.useRealTimers());

beforeEach(() => void overrideAlbums());

function renderArtistDetail(search = "") {
  return renderWithProviders(
    <>
      <Routes>
        <Route path="artists/:id" element={<ArtistDetail />} />
      </Routes>
      <Toaster />
    </>,
    { routerProps: { initialEntries: [`/artists/${ARTIST_ID}${search}`] } },
  );
}

/** Another artist with the name of `mockArtist`. */
const NAMESAKE = {
  id: "stray",
  name: "Radiohead",
  disambiguation: null,
  example_title: "Lift",
  track_count: 1,
  play_count: 0,
  decided_by: null,
};

describe("ArtistDetail", () => {
  it("renders identity fields from the detail response", async () => {
    overrideArtist(mockArtist);
    overrideTracks();

    renderArtistDetail();

    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
        "Radiohead",
      );
    });

    expect(screen.getByText("Group")).toBeInTheDocument();
    expect(screen.getByText("42 tracks")).toBeInTheDocument();
    expect(screen.getByText("1,234 plays")).toBeInTheDocument();

    const mbidLink = screen.getByRole("link", {
      name: "a74b1b7f-71a5-4011-9441-d0b5e4122711",
    });
    expect(mbidLink).toHaveAttribute(
      "href",
      "https://musicbrainz.org/artist/a74b1b7f-71a5-4011-9441-d0b5e4122711",
    );
  });

  it("leaves out the kind and the MBID that nobody knows", async () => {
    overrideArtist({ ...mockArtist, kind: null, mbid: null });
    overrideTracks();

    renderArtistDetail();

    expect(await screen.findByText("Tracks")).toBeInTheDocument();
    expect(screen.queryByText("Kind")).not.toBeInTheDocument();
    expect(screen.queryByText("MusicBrainz")).not.toBeInTheDocument();
  });

  it("flips the heart before the server answers, then unfavorites", async () => {
    const user = userEvent.setup();
    const calls: string[] = [];
    let favorited = false;
    overrideTracks();
    // Stateful favorite: the refetch after each write has to agree with the
    // optimistic flip, or the heart would snap back on its own.
    server.use(
      http.get("*/api/v1/artists/:artistId", () =>
        HttpResponse.json({ ...mockArtist, is_favorited: favorited }),
      ),
      http.post("*/api/v1/artists/:artistId/favorite", async () => {
        await delay(150);
        favorited = true;
        calls.push("POST");
        return HttpResponse.json(
          { artist_id: ARTIST_ID, is_favorited: true, changed: true },
          { status: 200 },
        );
      }),
      http.delete("*/api/v1/artists/:artistId/favorite", async () => {
        await delay(150);
        favorited = false;
        calls.push("DELETE");
        return new HttpResponse(null, { status: 204 });
      }),
    );

    renderArtistDetail();

    const toggle = await screen.findByRole("button", {
      name: "Favorite Radiohead",
    });
    expect(toggle).toHaveAttribute("aria-pressed", "false");

    await user.click(toggle);

    // Found while the POST is still in flight — this is the optimistic write,
    // not the response.
    const pressed = await screen.findByRole("button", {
      name: "Unfavorite Radiohead",
    });
    expect(pressed).toHaveAttribute("aria-pressed", "true");
    expect(calls).toEqual([]);

    await waitFor(() => {
      expect(calls).toEqual(["POST"]);
    });

    await user.click(
      screen.getByRole("button", { name: "Unfavorite Radiohead" }),
    );

    await waitFor(() => {
      expect(calls).toEqual(["POST", "DELETE"]);
    });
    expect(
      await screen.findByRole("button", { name: "Favorite Radiohead" }),
    ).toHaveAttribute("aria-pressed", "false");
  });

  it("flips the heart at the address of an artist that is part of another", async () => {
    overrideTracks();
    overrideArtist({ ...mockArtist, id: "lead", others: [NAMESAKE] });
    const calls: unknown[] = [];
    server.use(
      http.post("*/api/v1/artists/:artistId/favorite", ({ params }) => {
        calls.push(params.artistId);
        return new Promise<never>(() => {});
      }),
    );
    renderArtistDetail();

    await userEvent.click(
      await screen.findByRole("button", { name: "Favorite Radiohead" }),
    );

    expect(
      await screen.findByRole("button", { name: "Unfavorite Radiohead" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(calls).toEqual(["lead"]);
    // The favorite is still out, and holds up no answer about the artists.
    expect(screen.getByRole("button", { name: "Same artist" })).toBeEnabled();
  });

  it("says which of the artists with its name it is", async () => {
    overrideTracks();
    overrideArtist({
      ...mockArtist,
      same_name: { disambiguation: "Oxford band", example_title: "Creep" },
    });
    renderArtistDetail();

    expect(await screen.findByText("Oxford band")).toBeVisible();
  });

  it("shows two artists as one, with their music, before it says so", async () => {
    let joined = false;
    const answers: unknown[] = [];
    const listed = (rows: unknown[]) =>
      HttpResponse.json({
        data: rows,
        total: rows.length,
        limit: 25,
        offset: 0,
      });
    const kidA = makeAlbumSummary({ id: "kid-a", title: "Kid A" });
    const lift = makeAlbumSummary({ id: "lift", title: "Lift EP" });
    server.use(
      http.get("*/api/v1/artists/:artistId", async () => {
        await delay(50);
        return HttpResponse.json({
          ...mockArtist,
          // The address is a part's own, and the page shows the lead.
          id: "lead",
          track_count: joined ? 43 : 42,
          ...(joined
            ? { includes: [{ ...NAMESAKE, decided_by: "user" }] }
            : { others: [NAMESAKE] }),
        });
      }),
      http.get("*/api/v1/tracks", async () => {
        await delay(50);
        return listed([makeLibraryTrack({ title: joined ? "Lift" : "Creep" })]);
      }),
      http.get("*/api/v1/albums", async () => {
        await delay(50);
        return listed(joined ? [kidA, lift] : [kidA]);
      }),
      http.put(
        "*/api/v1/artists/:artistId/answers/:otherId",
        async ({ params, request }) => {
          answers.push([params.artistId, params.otherId, await request.json()]);
          joined = true;
          return HttpResponse.json({ replaced: [] });
        },
      ),
      http.put("*/api/v1/artists/answers", () => {
        joined = false;
        return new HttpResponse(null, { status: 204 });
      }),
    );
    renderArtistDetail();
    await screen.findByRole("link", { name: "Kid A" });

    await userEvent.click(
      await screen.findByRole("button", { name: "Same artist" }),
    );
    await screen.findByText("Radiohead is now shown as one artist");

    expect(answers).toEqual([["lead", "stray", { same: true }]]);
    expect(screen.getByText("Includes 1 other artist")).toBeVisible();
    expect(screen.queryByText("Other artists named Radiohead")).toBeNull();
    expect(screen.getByText("43 tracks")).toBeVisible();
    expect(screen.getByRole("link", { name: "Lift EP" })).toBeVisible();
    expect(screen.getAllByText("Lift").length).toBeGreaterThan(1);

    // The row that made the offer is gone.
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));

    expect(
      await screen.findByText("Other artists named Radiohead"),
    ).toBeVisible();
    expect(screen.queryByText("Includes 1 other artist")).toBeNull();
  });

  it("lists connector mappings with an external link", async () => {
    overrideArtist(mockArtist);
    overrideTracks();

    renderArtistDetail();

    await waitFor(() => {
      expect(screen.getByText("Connectors")).toBeInTheDocument();
    });

    const openLinks = screen.getAllByRole("link", { name: /Open/ });
    expect(openLinks).toHaveLength(1);
    expect(openLinks[0]).toHaveAttribute(
      "href",
      "https://open.spotify.com/artist/4Z8W4fKeB5YxbusRsdQVPb",
    );
    expect(openLinks[0]).toHaveAttribute("target", "_blank");
    expect(openLinks[0]).toHaveAttribute("rel", "noopener noreferrer");
    expect(screen.getByText("Primary")).toBeInTheDocument();
  });

  it("says when no service knows the artist", async () => {
    overrideArtist({ ...mockArtist, connector_mappings: [] });
    overrideTracks();

    renderArtistDetail();

    expect(
      await screen.findByText("Not mapped on any service yet."),
    ).toBeInTheDocument();
  });

  it("hides related projects when the connectors named none", async () => {
    overrideArtist(mockArtist);
    overrideTracks();

    renderArtistDetail();

    await waitFor(() => {
      expect(screen.getByText("Connectors")).toBeInTheDocument();
    });
    expect(screen.queryByText("Related Projects")).not.toBeInTheDocument();
  });

  it("renders related projects when a connector named some", async () => {
    overrideArtist({
      ...mockArtist,
      related: [
        {
          name: "Thom Yorke",
          relation: "member",
          connector_name: "musicbrainz",
          identifier: null,
        },
        {
          name: "Radio Head",
          relation: "alias",
          connector_name: "musicbrainz",
          identifier: null,
        },
      ],
    });
    overrideTracks();

    renderArtistDetail();

    expect(await screen.findByText("Related Projects")).toBeInTheDocument();
    expect(screen.getByText("Thom Yorke")).toBeInTheDocument();
    expect(screen.getByText("member")).toBeInTheDocument();
    expect(screen.getByText("alias")).toBeInTheDocument();
  });

  it("queries the tracks list filtered to this artist", async () => {
    overrideArtist(mockArtist);
    const seen = overrideTracks([
      {
        id: 1,
        title: "Paranoid Android",
        artists: [{ name: "Radiohead", artist_id: ARTIST_ID }],
        album: "OK Computer",
        duration_ms: 386000,
        isrc: null,
        connector_names: ["spotify"],
        is_liked: true,
      },
    ]);

    renderArtistDetail();

    await waitFor(() => {
      expect(seen.length).toBeGreaterThan(0);
    });
    expect(seen[0]?.searchParams.get("artist_id")).toBe(ARTIST_ID);
    expect(
      (await screen.findAllByText("Paranoid Android")).length,
    ).toBeGreaterThan(0);
  });

  it("shows the songs outside the library of an artist with no other", async () => {
    overrideArtist({ ...mockArtist, track_count: 0 });
    overrideOutsideLibrary();
    renderArtistDetail();

    expect((await screen.findAllByText("Creep")).length).toBeGreaterThan(0);
    expect(
      screen.getByText(
        "Not in your library: you haven't played, liked, rated, tagged or saved them.",
      ),
    ).toBeInTheDocument();

    await userEvent.click(screen.getByLabelText("Go to next page"));

    expect((await screen.findAllByText("Lift")).length).toBeGreaterThan(0);
  });

  it("stays on the second page of those songs when it loads there", async () => {
    const seen = overrideOutsideLibrary();
    server.use(
      http.get("*/api/v1/artists/:artistId", async () => {
        // The tracks do not wait for the artist, and they answer first.
        await waitFor(() => expect(seen).not.toHaveLength(0));
        await delay(50);
        return HttpResponse.json({ ...mockArtist, track_count: 0 });
      }),
    );
    renderArtistDetail("?page=2");

    expect((await screen.findAllByText("Lift")).length).toBeGreaterThan(0);
    expect(seen.map((url) => url.searchParams.get("offset"))).toEqual([
      "25",
      "25",
    ]);
  });

  it("lists the newest albums, and leads to all of them", async () => {
    overrideArtist(mockArtist);
    overrideTracks();
    const seen = overrideAlbums(
      [makeAlbumSummary({ id: "kid-a", title: "Kid A", track_count: 1 })],
      9,
    );
    renderArtistDetail();

    expect(await screen.findByRole("link", { name: "Kid A" })).toHaveAttribute(
      "href",
      "/albums/kid-a",
    );
    expect(
      screen.getByRole("link", { name: "View all 9 albums" }),
    ).toHaveAttribute("href", `/albums?artist=${ARTIST_ID}`);
    expect(Object.fromEntries(seen[0].searchParams)).toEqual({
      artist_id: ARTIST_ID,
      sort: "release_date_desc",
      limit: "6",
    });
  });

  it("fills in what is being looked up", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    overrideTracks();
    overrideArtist({ ...mockArtist, kind: null, details_pending: true });
    renderArtistDetail();
    await screen.findByRole("heading", { name: "Radiohead" });
    expect(screen.queryByText("Group")).not.toBeInTheDocument();

    overrideArtist(mockArtist);
    await act(() => vi.advanceTimersByTimeAsync(3_000));

    expect(await screen.findByText("Group")).toBeInTheDocument();
  });

  it("fills in an album that is being looked up", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    overrideArtist(mockArtist);
    overrideTracks();
    const kidA = makeAlbumSummary({ id: "kid-a", title: "Kid A" });
    server.use(
      http.get(
        "*/api/v1/albums",
        () =>
          HttpResponse.json({
            data: [kidA],
            total: 1,
            limit: 6,
            offset: 0,
            details_pending: true,
          }),
        { once: true },
      ),
    );
    renderArtistDetail();
    await screen.findByRole("link", { name: "Kid A" });

    overrideAlbums([{ ...kidA, release_date: "2000-10-02T00:00:00Z" }]);
    await act(() => vi.advanceTimersByTimeAsync(3_000));

    expect(await screen.findByText(/^2000 · /)).toBeInTheDocument();
  });

  it("counts all of the artist's tracks on the second page", async () => {
    overrideArtist(mockArtist);
    server.use(
      http.get("*/api/v1/tracks", ({ request }) => {
        const hasCursor = new URL(request.url).searchParams.has("cursor");
        return HttpResponse.json({
          data: [makeLibraryTrack({ title: "Paranoid Android" })],
          total: hasCursor ? null : 60,
          limit: 25,
          offset: hasCursor ? 25 : 0,
          next_cursor: "cursor",
        });
      }),
    );
    renderArtistDetail();
    // The tracks mount anew when the artist arrives.
    await screen.findByRole("heading", { level: 1, name: "Radiohead" });

    await userEvent.click(await screen.findByLabelText("Go to next page"));

    expect(await screen.findByText("26–50 of 60")).toBeInTheDocument();
  });
});
