import { HttpResponse, http } from "msw";
import { Route, Routes } from "react-router";
import { toast } from "sonner";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Toaster } from "#/components/ui/sonner";
import { makePlaylistDetail, makePlaylistSummary } from "#/test/factories";
import { preferenceWrites } from "#/test/preference-writes";
import { server } from "#/test/setup";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
} from "#/test/test-utils";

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
  like_status: {
    spotify: { is_liked: true, liked_at: "2025-03-15T10:30:00Z" },
    lastfm: { is_liked: false, liked_at: null },
  },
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
  afterEach(() => {
    toast.dismiss();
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

  it("shows the release day that the API gives, west of UTC", async () => {
    vi.stubEnv("TZ", "America/Los_Angeles");
    overrideTrackDetail({ ...mockTrack, release_date: "1997-01-01T00:00:00Z" });

    renderTrackDetail();

    expect(await screen.findByText("Jan 1, 1997")).toBeInTheDocument();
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

  it("displays track metadata when loaded", async () => {
    overrideTrackDetail(mockTrack);

    renderTrackDetail();

    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
        "Paranoid Android",
      );
    });

    expect(screen.getAllByText("Radiohead").length).toBeGreaterThan(0);
    expect(screen.getByText("OK Computer")).toBeInTheDocument();
    expect(screen.getByText("6:26")).toBeInTheDocument();
    expect(screen.getByText(/1997/)).toBeInTheDocument();
    expect(screen.getByText("GBAYE9700100")).toBeInTheDocument();
  });

  it("displays connector mappings with provenance badges", async () => {
    overrideTrackDetail(mockTrack);

    renderTrackDetail();

    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
        "Paranoid Android",
      );
    });

    // Match method badges
    expect(screen.getByText("Direct")).toBeInTheDocument();
    expect(screen.getByText("Artist/Title")).toBeInTheDocument();

    // Confidence badges
    expect(screen.getByText("100%")).toBeInTheDocument();
    expect(screen.getByText("85%")).toBeInTheDocument();

    // Manual override badge
    expect(screen.getByText("Manual")).toBeInTheDocument();
  });

  it("shows title mismatch warning when connector title differs", async () => {
    overrideTrackDetail(mockTrack);

    renderTrackDetail();

    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
        "Paranoid Android",
      );
    });

    // The title mismatch warning text
    expect(screen.getByText(/Service title differs/)).toBeInTheDocument();
  });

  it("displays like status per service", async () => {
    overrideTrackDetail(mockTrack);

    renderTrackDetail();

    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
        "Paranoid Android",
      );
    });

    expect(screen.getByText("spotify")).toBeInTheDocument();
    expect(screen.getByText("lastfm")).toBeInTheDocument();
    expect(screen.getByText("Liked")).toBeInTheDocument();
    expect(screen.getByText("Not liked")).toBeInTheDocument();
  });

  it("displays play summary", async () => {
    overrideTrackDetail(mockTrack);

    renderTrackDetail();

    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
        "Paranoid Android",
      );
    });

    expect(screen.getByText("127")).toBeInTheDocument();
  });

  it("displays playlists containing the track", async () => {
    overrideTrackDetail(mockTrack);

    renderTrackDetail();

    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
        "Paranoid Android",
      );
    });

    expect(screen.getByText("Chill Vibes")).toBeInTheDocument();
    expect(screen.getByText("Rock Classics")).toBeInTheDocument();
    expect(screen.getByText("Relaxing tracks")).toBeInTheDocument();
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

  it("shows back link to library", async () => {
    overrideTrackDetail(mockTrack);

    renderTrackDetail();

    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
        "Paranoid Android",
      );
    });

    const backLink = screen.getByRole("link", { name: /Library/ });
    expect(backLink).toBeInTheDocument();
    expect(backLink).toHaveAttribute("href", "/library");
  });

  it("shows merge button", async () => {
    overrideTrackDetail(mockTrack);

    renderTrackDetail();

    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
        "Paranoid Android",
      );
    });

    expect(screen.getByText("Merge with...")).toBeInTheDocument();
  });

  it("shows empty play history when no plays", async () => {
    overrideTrackDetail({
      ...mockTrack,
      play_summary: { total_plays: 0, first_played: null, last_played: null },
    });

    renderTrackDetail();

    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
        "Paranoid Android",
      );
    });

    expect(screen.getByText("No play history recorded.")).toBeInTheDocument();
  });

  it("shows empty playlists state", async () => {
    overrideTrackDetail({ ...mockTrack, playlists: [] });

    renderTrackDetail();

    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
        "Paranoid Android",
      );
    });

    expect(screen.getByText("Not in any playlists.")).toBeInTheDocument();
  });

  it("shows text labels on mapping action buttons", async () => {
    overrideTrackDetail(mockTrack);

    renderTrackDetail();

    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
        "Paranoid Android",
      );
    });

    expect(screen.getAllByText("Relink").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Unlink").length).toBeGreaterThan(0);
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
});
