import { HttpResponse, http } from "msw";
import { Route, Routes } from "react-router";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Toaster } from "#/components/ui/sonner";
import {
  makeConnectorMetadata,
  makePlaylistDetail,
  makePlaylistEntries,
  makePlaylistSummary,
} from "#/test/factories";
import { preferenceWrites } from "#/test/preference-writes";
import { server } from "#/test/setup";
import {
  renderWithProviders,
  screen,
  stubNarrowContainer,
  userEvent,
  waitFor,
  within,
} from "#/test/test-utils";

import { PlaylistDetail } from "./PlaylistDetail";
import { TrackDetail } from "./TrackDetail";

const mockTrack = {
  id: 42,
  title: "Paranoid Android",
  artists: [{ name: "Radiohead" }],
  album: "OK Computer",
  duration_ms: 386000,
  release_date: "1997-06-16",
  isrc: "GBAYE9700100",
  connector_mappings: [
    {
      mapping_id: 10,
      connector_name: "spotify",
      connector_track_id: "sp-123",
      match_method: "direct_import",
      confidence: 100,
      origin: "automatic",
      is_primary: true,
      connector_track_title: "Paranoid Android",
      connector_track_artists: ["Radiohead"],
    },
    {
      mapping_id: 20,
      connector_name: "lastfm",
      connector_track_id: "lf-456",
      match_method: "artist_title",
      confidence: 85,
      origin: "manual_override",
      is_primary: true,
      connector_track_title: "Paranoid Android - Remastered",
      connector_track_artists: ["Radiohead"],
    },
  ],
  play_summary: {
    total_plays: 127,
    first_played: "2024-01-10T14:00:00Z",
    last_played: "2026-02-28T20:15:00Z",
  },
  playlists: [
    { id: 1, name: "Chill Vibes", description: "Relaxing tracks" },
    { id: 2, name: "Rock Classics", description: null },
  ],
};

function overrideTrackDetail(data: Record<string, unknown>, status = 200) {
  server.use(
    http.get("*/api/v1/tracks/:trackId", () => {
      return HttpResponse.json(data, { status });
    }),
  );
}

function renderTrackDetail(trackId = 42) {
  return renderWithProviders(
    <>
      <Routes>
        <Route path="library/:id" element={<TrackDetail />} />
      </Routes>
      <Toaster />
    </>,
    { routerProps: { initialEntries: [`/library/${trackId}`] } },
  );
}

describe("TrackDetail", () => {
  beforeEach(() => {
    server.use(
      http.get("*/api/v1/plays", () =>
        HttpResponse.json({ data: [], next_cursor: null }),
      ),
      http.get("*/api/v1/plays/histogram", () =>
        HttpResponse.json({ bins: [], bucket: "month" }),
      ),
    );
  });
  afterEach(() => {
    toast.dismiss();
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });

  it("says why a song outside the library is in no list, until it is rated", async () => {
    let outsideLibrary = true;
    server.use(
      http.get("*/api/v1/tracks/:trackId", () =>
        HttpResponse.json({ ...mockTrack, outside_library: outsideLibrary }),
      ),
      preferenceWrites(() => {
        outsideLibrary = false;
      }),
    );
    renderTrackDetail();
    const note =
      "Not in your library: you haven't played, liked, rated, tagged or saved it.";
    expect(await screen.findByText(note)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /^Star/ }));

    await waitFor(() =>
      expect(screen.queryByText(note)).not.toBeInTheDocument(),
    );
  });

  it("links the album to its page, and an album with no page is plain text", async () => {
    overrideTrackDetail({ ...mockTrack, album_id: "ok" });
    const { unmount } = renderTrackDetail();
    expect(
      await screen.findByRole("link", { name: "OK Computer" }),
    ).toHaveAttribute("href", "/albums/ok");
    unmount();

    overrideTrackDetail({ ...mockTrack, album_id: null });
    renderTrackDetail();
    expect(await screen.findByText("OK Computer")).toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: "OK Computer" }),
    ).not.toBeInTheDocument();
  });

  it("renders loading skeleton initially", () => {
    renderTrackDetail();
    const skeletons = document.querySelectorAll('[data-slot="skeleton"]');
    expect(skeletons.length).toBeGreaterThan(0);
  });

  it("links a resolved artist credit and leaves an unresolved one as text", async () => {
    overrideTrackDetail({
      ...mockTrack,
      artists: [
        { name: "Radiohead", artist_id: "art-1" },
        { name: "Unresolved Guest" },
      ],
    });

    renderTrackDetail();

    const link = await screen.findByRole("link", { name: "Radiohead" });
    expect(link).toHaveAttribute("href", "/artists/art-1");
    expect(screen.getByText(/Unresolved Guest/)).toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: "Unresolved Guest" }),
    ).not.toBeInTheDocument();
  });

  it("sets the preference, and undoes it", async () => {
    let preference: string | null = "hmm";
    server.use(
      http.get("*/api/v1/tracks/:trackId", () =>
        HttpResponse.json({ ...mockTrack, preference }),
      ),
      http.post("*/api/v1/tracks/preferences/batch", async ({ request }) => {
        const { changes } = (await request.json()) as {
          changes: { state: string | null }[];
        };
        preference = changes[0].state;
        return HttpResponse.json({ changed: 1, tracks: [] });
      }),
    );
    const user = userEvent.setup();
    renderTrackDetail();

    await user.click(await screen.findByRole("button", { name: /^Star/ }));
    await user.click(await screen.findByRole("button", { name: "Undo" }));

    await waitFor(() => expect(preference).toBe("hmm"));
    expect(screen.getByRole("button", { name: /^Hmm/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("lists a playlist that the track was just added to", async () => {
    const playlists = [...mockTrack.playlists];
    server.use(
      http.get("*/api/v1/tracks/:trackId", () =>
        HttpResponse.json({ ...mockTrack, playlists }),
      ),
      http.get("*/api/v1/playlists", () =>
        HttpResponse.json({
          data: [makePlaylistSummary({ id: "p3", name: "Low Tide" })],
          total: 1,
          limit: 20,
          offset: 0,
        }),
      ),
      http.post("*/api/v1/playlists/p3/tracks", () => {
        playlists.push({ id: 3, name: "Low Tide", description: null });
        return HttpResponse.json(makePlaylistDetail({ name: "Low Tide" }));
      }),
    );
    const user = userEvent.setup();
    renderTrackDetail();

    await user.click(
      await screen.findByRole("button", { name: "Add to playlist" }),
    );
    await user.click(await screen.findByRole("option", { name: /Low Tide/ }));

    expect(
      await screen.findByRole("link", { name: "Low Tide" }),
    ).toBeInTheDocument();
  });

  it("gives the album, the release year and the length, west of UTC too", async () => {
    vi.stubEnv("TZ", "America/Los_Angeles");
    overrideTrackDetail({ ...mockTrack, release_date: "1997-01-01T00:00:00Z" });
    renderTrackDetail();

    const album = await screen.findByText("OK Computer");
    expect(album.parentElement).toHaveTextContent("OK Computer · 1997 · 6:26");
  });

  it("reads well with no plays, cover, album, playlists or services", async () => {
    overrideTrackDetail({
      ...mockTrack,
      album: null,
      release_date: null,
      duration_ms: null,
      isrc: null,
      connector_mappings: [],
      playlists: [],
      play_summary: { total_plays: 0, first_played: null, last_played: null },
    });
    renderTrackDetail();

    expect(
      await screen.findByText(
        "No plays yet. They show here after the next import.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText("Not in a playlist yet.")).toBeInTheDocument();
    expect(screen.getByText("No service has this song")).toBeInTheDocument();
    expect(screen.getByText("Not rated yet")).toBeInTheDocument();
    expect(screen.queryByText("Listen on")).not.toBeInTheDocument();
    expect(document.body).not.toHaveTextContent("—");
  });

  it("says in words what the rating means", async () => {
    overrideTrackDetail({ ...mockTrack, preference: "hmm" });
    renderTrackDetail();

    expect(await screen.findByText("Hmm")).toBeInTheDocument();
    expect(screen.getByText(/need to listen/)).toBeInTheDocument();
  });

  it("offers the song only where music plays, at the primary record", async () => {
    const [spotify, lastfm] = mockTrack.connector_mappings;
    server.use(
      http.get("*/api/v1/connectors", () =>
        HttpResponse.json([
          makeConnectorMetadata({ name: "spotify" }),
          makeConnectorMetadata({ name: "lastfm" }),
          makeConnectorMetadata({ name: "tidal" }),
        ]),
      ),
    );
    overrideTrackDetail({
      ...mockTrack,
      connector_mappings: [
        { ...spotify, external_url: "https://spotify.test/main" },
        {
          ...spotify,
          mapping_id: 11,
          is_primary: false,
          external_url: "https://spotify.test/spare",
        },
        { ...lastfm, external_url: "https://lastfm.test/song" },
      ],
    });
    renderTrackDetail();

    const label = await screen.findByText("Listen on");
    const links = within(label.parentElement as HTMLElement).getAllByRole(
      "link",
    );
    expect(links.map((link) => link.getAttribute("href"))).toEqual([
      "https://spotify.test/main",
    ]);
  });

  describe("matching details", () => {
    const details = () => screen.getByRole("group");
    const withSpotify = (mapping: Record<string, unknown>) =>
      overrideTrackDetail({
        ...mockTrack,
        connector_mappings: [
          { ...mockTrack.connector_mappings[0], ...mapping },
        ],
      });

    it("stay closed for sure matches, and hold what repairs them", async () => {
      overrideTrackDetail(mockTrack);
      renderTrackDetail();

      const summary = await screen.findByText("Matching details");
      expect(details()).not.toHaveAttribute("open");
      expect(screen.queryByText(/Check the match/)).not.toBeInTheDocument();

      await userEvent.click(summary);

      expect(details()).toHaveAttribute("open");
      expect(within(details()).getByText("GBAYE9700100")).toBeInTheDocument();
      expect(
        within(details()).getByRole("button", { name: "Merge with…" }),
      ).toBeInTheDocument();
    });

    it("open for another version, and a line under the header leads there", async () => {
      Element.prototype.scrollIntoView = vi.fn();
      withSpotify({ connector_track_title: "Paranoid Android (Live)" });
      renderTrackDetail();

      expect(
        await screen.findByText(
          /Spotify has this as “Paranoid Android \(Live\)”\./,
        ),
      ).toBeInTheDocument();
      expect(details()).toHaveAttribute("open");
      expect(details()).toHaveTextContent("1 service record · 1 to check");

      await userEvent.click(
        screen.getByRole("button", { name: "Check the match" }),
      );
      expect(details().querySelector("summary")).toHaveFocus();
    });

    it("open for a match below 80 percent, and say how sure mixd is", async () => {
      withSpotify({ confidence: 62 });
      renderTrackDetail();

      expect(
        await screen.findByText(
          /only 62% sure that this is the song on Spotify/,
        ),
      ).toBeInTheDocument();
      expect(details()).toHaveAttribute("open");
    });
  });

  describe("a match that is right", () => {
    /** A server that keeps which records the user confirmed. */
    function serveMatches(...titles: string[]) {
      const confirmed: string[] = [];
      let mappings = titles.map((connector_track_title, i) => ({
        ...mockTrack.connector_mappings[0],
        mapping_id: `m-${i}`,
        connector_track_title,
      }));
      server.use(
        http.get("*/api/v1/tracks/:trackId", () =>
          HttpResponse.json({ ...mockTrack, connector_mappings: mappings }),
        ),
        http.patch(
          "*/api/v1/tracks/:trackId/mappings/:mappingId/confirm",
          ({ params }) => {
            confirmed.push(String(params.mappingId));
            mappings = mappings.map((m) =>
              m.mapping_id === params.mappingId
                ? { ...m, origin: "manual_override" }
                : m,
            );
            return HttpResponse.json({
              ...mockTrack,
              connector_mappings: mappings,
            });
          },
        ),
      );
      return confirmed;
    }

    it("is confirmed beside the warning, which goes", async () => {
      const confirmed = serveMatches("Paranoid Android (Live)");
      renderTrackDetail();

      const line = (await screen.findByText(/Spotify has this as/))
        .parentElement as HTMLElement;
      await userEvent.click(
        within(line).getByRole("button", { name: "This is right" }),
      );

      expect(await screen.findByText("Match confirmed")).toBeInTheDocument();
      expect(screen.queryByText(/Spotify has this as/)).not.toBeInTheDocument();
      expect(screen.getByText("Confirmed by you")).toBeInTheDocument();
      expect(confirmed).toEqual(["m-0"]);
      expect(
        screen.queryByRole("button", { name: "Undo" }),
      ).not.toBeInTheDocument();
      // The button is gone, so the focus goes to the section about matches.
      expect(
        screen.getByText("Matching details").closest("summary"),
      ).toHaveFocus();
    });

    it("comes first in the row of a doubtful record, and in no other", async () => {
      serveMatches("Paranoid Android", "Paranoid Android (Live)");
      renderTrackDetail();

      const [doubtful, sure] = within(
        await screen.findByRole("group"),
      ).getAllByRole("listitem");
      expect(within(doubtful).getAllByRole("button")[0]).toHaveTextContent(
        "This is right",
      );
      expect(
        within(sure).queryByRole("button", { name: "This is right" }),
      ).not.toBeInTheDocument();
    });

    it("leaves the others of several doubtful matches to check", async () => {
      const confirmed = serveMatches(
        "Paranoid Android (Live)",
        "Paranoid Android (Demo)",
        "Paranoid Android (Remix)",
      );
      renderTrackDetail();

      const line = (
        await screen.findByText(/3 service records may be another song/)
      ).parentElement as HTMLElement;
      expect(
        within(line).getByRole("button", { name: "Check the matches" }),
      ).toBeInTheDocument();
      // Which of them would be right?
      expect(
        within(line).queryByRole("button", { name: "This is right" }),
      ).not.toBeInTheDocument();

      await userEvent.click(
        screen.getAllByRole("button", { name: "This is right" })[1],
      );

      expect(
        await screen.findByText(/2 service records may be another song/),
      ).toBeInTheDocument();
      expect(confirmed).toEqual(["m-1"]);
    });

    it("keeps the warning when the server refuses", async () => {
      serveMatches("Paranoid Android (Live)");
      server.use(
        http.patch("*/api/v1/tracks/:trackId/mappings/:mappingId/confirm", () =>
          HttpResponse.json(
            { error: { code: "CONFLICT", message: "Changed meanwhile" } },
            { status: 409 },
          ),
        ),
      );
      renderTrackDetail();

      await userEvent.click(
        (await screen.findAllByRole("button", { name: "This is right" }))[0],
      );

      expect(
        await screen.findByText("Couldn't confirm the match"),
      ).toBeInTheDocument();
      expect(screen.getByText(/Spotify has this as/)).toBeInTheDocument();
    });
  });

  it.each([
    ["row", false],
    ["card", true],
  ])(
    "goes back to the playlist that a %s of it opened the song from",
    async (_, isNarrow) => {
      if (isNarrow) stubNarrowContainer();
      const [entry] = makePlaylistEntries([
        { title: "Paranoid Android", artist: "Radiohead", duration_ms: 1 },
      ]);
      server.use(
        http.get("*/api/v1/playlists/p-1", () =>
          HttpResponse.json(makePlaylistDetail({ track_count: 1 })),
        ),
        http.get("*/api/v1/playlists/p-1/tracks", () =>
          HttpResponse.json({ data: [entry], total: 1, limit: 50, offset: 0 }),
        ),
        http.get("*/api/v1/playlists/p-1/links", () => HttpResponse.json([])),
      );
      overrideTrackDetail(mockTrack);
      renderWithProviders(
        <Routes>
          <Route path="playlists/:id" element={<PlaylistDetail />} />
          <Route path="library/:id" element={<TrackDetail />} />
        </Routes>,
        { routerProps: { initialEntries: ["/playlists/p-1?sort=title"] } },
      );

      await userEvent.click(
        await screen.findByRole("link", { name: "Paranoid Android" }),
      );

      expect(
        await screen.findByRole("link", { name: "Playlist" }),
      ).toHaveAttribute("href", "/playlists/p-1?sort=title");
    },
  );

  it("shows eight playlists, then all of them", async () => {
    overrideTrackDetail({
      ...mockTrack,
      playlists: Array.from({ length: 10 }, (_, i) => ({
        id: i,
        name: `List ${i}`,
      })),
    });
    renderTrackDetail();

    await screen.findByText("Playlists · 10");
    expect(screen.getAllByRole("link", { name: /^List/ })).toHaveLength(8);
    await userEvent.click(screen.getByRole("button", { name: "Show 2 more" }));
    expect(screen.getAllByRole("link", { name: /^List/ })).toHaveLength(10);
    expect(screen.getByRole("link", { name: "List 8" })).toHaveFocus();
  });

  it("shows eight tags, and the rest in the dialog that adds one", async () => {
    overrideTrackDetail({
      ...mockTrack,
      tags: Array.from({ length: 10 }, (_, i) => `tag${i}`),
    });
    renderTrackDetail();

    const more = await screen.findByRole("button", { name: "+2 more" });
    expect(screen.queryByText("tag9")).not.toBeInTheDocument();
    await userEvent.click(more);
    expect(
      within(await screen.findByRole("dialog")).getByText("tag9"),
    ).toBeInTheDocument();
  });
});
