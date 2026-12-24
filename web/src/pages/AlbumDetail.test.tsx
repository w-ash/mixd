import { act } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { Link, Route, Routes } from "react-router";
import { toast } from "sonner";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AlbumDetailSchema } from "#/api/generated/model/albumDetailSchema";
import type { AlbumTrackSchema } from "#/api/generated/model/albumTrackSchema";
import type { LibraryTrackSchema } from "#/api/generated/model/libraryTrackSchema";
import { Toaster } from "#/components/ui/sonner";
import { makeAlbumDetail, makeLibraryTrack } from "#/test/factories";
import { preferenceWrites } from "#/test/preference-writes";
import { server } from "#/test/setup";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
  within,
} from "#/test/test-utils";

import { AlbumDetail } from "./AlbumDetail";
import { Library } from "./Library";

const on = (
  track_number: number | null,
  track: Partial<LibraryTrackSchema>,
  disc_number: number | null = 1,
): AlbumTrackSchema => ({
  disc_number,
  track_number,
  track: makeLibraryTrack({ id: track.title, album_id: "low", ...track }),
});

const LOW_WATER = makeAlbumDetail(
  [
    on(1, { title: "Kelp" }),
    on(3, { title: "Saltmarsh", preference: "yah", tags: ["autumn"] }),
  ],
  {
    id: "low",
    title: "Low Water",
    artists: [{ name: "Halden Fjord", artist_id: "halden" }],
    album_type: "album",
    secondary_types: ["live"],
    release_date: "1997-01-01T00:00:00Z",
    release_group_mbid: "mbid-low",
    cover_url: "https://cdn.example/low.jpg",
    connector_mappings: [
      {
        connector_name: "spotify",
        connector_album_identifier: "sp",
        title: "Low Water (Remastered)",
        is_primary: true,
        match_method: "direct",
        confidence: 100,
        external_url: "https://open.example/album/sp",
      },
    ],
  },
);

/** One album, which the Library lists too, and which keeps what is written to it. */
function installAlbum(album: AlbumDetailSchema) {
  let tracks = album.tracks;
  const edit = (id: unknown, change: Partial<LibraryTrackSchema>) => {
    tracks = tracks.map((entry) =>
      entry.track.id === id
        ? { ...entry, track: { ...entry.track, ...change } }
        : entry,
    );
  };
  server.use(
    http.get("*/api/v1/albums/:id", () =>
      HttpResponse.json({ ...album, tracks }),
    ),
    http.get("*/api/v1/tracks", () =>
      HttpResponse.json({
        data: tracks.map(({ track }) => track),
        total: tracks.length,
        limit: 50,
        offset: 0,
      }),
    ),
    http.get("*/api/v1/tags", () => HttpResponse.json([])),
    preferenceWrites((changes) => {
      for (const { track_id, state } of changes) {
        edit(track_id, { preference: state });
      }
    }),
  );
}

function renderAlbum() {
  return renderWithProviders(
    <>
      <Routes>
        <Route path="/albums/:id" element={<AlbumDetail />} />
        <Route path="/library" element={<Library />} />
      </Routes>
      <Link to="/library">To the Library</Link>
      <Link to="/albums/low">To the album</Link>
      <Toaster />
    </>,
    { routerProps: { initialEntries: ["/albums/low"] } },
  );
}

const user = userEvent.setup();
const preferenceOf = (title: string, state: string) =>
  screen.findByRole("button", { name: `Preference for ${title}: ${state}` });

afterEach(() => {
  toast.dismiss();
  vi.unstubAllEnvs();
  vi.useRealTimers();
});

describe("AlbumDetail", () => {
  it("fills in what is being looked up", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const bare = { ...LOW_WATER, album_type: null, secondary_types: [] };
    installAlbum({ ...bare, details_pending: true });
    renderAlbum();
    await screen.findByRole("heading", { name: LOW_WATER.title });
    expect(screen.queryByText("Type")).not.toBeInTheDocument();

    installAlbum({ ...bare, album_type: "ep" });
    await act(() => vi.advanceTimersByTimeAsync(3_000));

    expect(await screen.findByText("EP")).toBeInTheDocument();
  });

  it("says that an album's songs are not in the library, and shows them", async () => {
    installAlbum({
      ...LOW_WATER,
      track_count: 0,
      tracks: [on(1, { title: "Kelp", outside_library: true })],
    });
    renderAlbum();

    expect(
      await screen.findByText(
        "Not in your library: you haven't played, liked, rated, tagged or saved them.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText("In your library")).not.toBeInTheDocument();
    expect(screen.getAllByText("Kelp").length).toBeGreaterThan(0);
  });

  it("shows the album's facts, its own year west of UTC, and where it is known", async () => {
    vi.stubEnv("TZ", "America/Los_Angeles");
    installAlbum(LOW_WATER);
    renderAlbum();

    expect(
      await screen.findByRole("heading", { level: 1, name: "Low Water" }),
    ).toBeInTheDocument();
    expect(
      screen.getAllByRole("link", { name: "Halden Fjord" })[0],
    ).toHaveAttribute("href", "/artists/halden");
    expect(screen.getByAltText("Cover of Low Water")).toHaveAttribute(
      "src",
      "https://cdn.example/low.jpg",
    );
    expect(screen.getByText("Album, Live")).toBeInTheDocument();
    expect(screen.getByText("1997")).toBeInTheDocument();
    expect(screen.getByText("2 tracks · 7 min")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "mbid-low" })).toHaveAttribute(
      "href",
      "https://musicbrainz.org/release-group/mbid-low",
    );
    expect(screen.getByText("Low Water (Remastered)")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open" })).toHaveAttribute(
      "href",
      "https://open.example/album/sp",
    );
  });

  it("numbers the tracks and heads each disc", async () => {
    installAlbum({
      ...LOW_WATER,
      tracks: [
        on(3, { title: "Kelp" }),
        on(1, { title: "Saltmarsh" }, 2),
        on(null, { title: "Room Tone" }, null),
      ],
    });
    renderAlbum();
    await screen.findByText("Kelp");

    const rows = screen
      .getAllByRole("row")
      .slice(1)
      .map((row) =>
        within(row)
          .queryAllByText(
            /^(Disc \d|Other tracks|Kelp|Saltmarsh|Room Tone|\d)$/,
          )
          .map((el) => el.textContent),
      );
    expect(rows).toEqual([
      ["Disc 1"],
      ["3", "Kelp"],
      ["Disc 2"],
      ["1", "Saltmarsh"],
      ["Other tracks"],
      ["Room Tone"],
    ]);
  });

  it("leaves out what no service states, and says how to look the album up", async () => {
    installAlbum(
      makeAlbumDetail([on(null, { title: "Kelp" }, null)], {
        id: "low",
        title: "Low Water",
        artists: [],
        is_various: true,
      }),
    );
    renderAlbum();

    expect(await screen.findByText("Various Artists")).toBeInTheDocument();
    for (const label of ["Type", "Released", "MusicBrainz"]) {
      expect(screen.queryByText(label)).not.toBeInTheDocument();
    }
    expect(
      screen.queryByRole("columnheader", { name: "#" }),
    ).not.toBeInTheDocument();
  });

  /** The next rating waits for the returned function. The one after goes through. */
  function holdRating(answer?: () => Response) {
    const held = Promise.withResolvers<void>();
    server.use(
      http.post(
        "*/api/v1/tracks/preferences/batch",
        async () => {
          await held.promise;
          return answer?.();
        },
        { once: true },
      ),
    );
    return held.resolve;
  }

  it("shows a rating before the server answers, and undoes it", async () => {
    installAlbum(LOW_WATER);
    const release = holdRating();
    renderAlbum();

    await user.click(await preferenceOf("Kelp", "not set"));
    await user.click(
      await screen.findByRole("menuitemradio", { name: /^Star/ }),
    );

    expect(await preferenceOf("Kelp", "Star")).toBeInTheDocument();
    release();
    await user.click(await screen.findByRole("button", { name: "Undo" }));
    expect(await preferenceOf("Kelp", "not set")).toBeInTheDocument();
    expect(await preferenceOf("Saltmarsh", "Yah")).toBeInTheDocument();
  });

  it("shows the same rating as the Library, through a change and an Undo there", async () => {
    installAlbum(LOW_WATER);
    renderAlbum();
    await user.click(await preferenceOf("Kelp", "not set"));
    await user.click(
      await screen.findByRole("menuitemradio", { name: /^Star/ }),
    );
    await screen.findByText("Kelp set to Star");

    // The offer to undo ends with the page that it was made on.
    await user.click(screen.getByRole("link", { name: "To the Library" }));
    await screen.findByRole("heading", { level: 1, name: "Library" });
    await user.click(await preferenceOf("Kelp", "Star"));
    await user.click(
      await screen.findByRole("menuitemradio", { name: /^Yah/ }),
    );
    const saved = await screen.findByText("Kelp set to Yah");
    expect(await preferenceOf("Kelp", "Yah")).toBeInTheDocument();
    const toastItem = saved.closest("li") as HTMLElement;
    await user.click(within(toastItem).getByRole("button", { name: "Undo" }));
    expect(await preferenceOf("Kelp", "Star")).toBeInTheDocument();

    await user.click(screen.getByRole("link", { name: "To the album" }));
    await screen.findByRole("heading", { level: 1, name: "Low Water" });
    expect(await preferenceOf("Kelp", "Star")).toBeInTheDocument();
  });

  it("offers no way to the album that is already open", async () => {
    installAlbum(LOW_WATER);
    renderAlbum();

    await user.click(
      await screen.findByRole("button", { name: "More actions for Kelp" }),
    );

    expect(
      await screen.findByRole("menuitem", { name: "Edit tags…" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("menuitem", { name: "Go to album" }),
    ).not.toBeInTheDocument();
  });

  it("takes a rating back when the server refuses it", async () => {
    installAlbum(LOW_WATER);
    const refuse = holdRating(() =>
      HttpResponse.json(
        { error: { code: "NOT_FOUND", message: "No such track" } },
        { status: 404 },
      ),
    );
    renderAlbum();

    await user.click(await preferenceOf("Saltmarsh", "Yah"));
    await user.click(
      await screen.findByRole("menuitemradio", { name: /^Nah/ }),
    );
    expect(await preferenceOf("Saltmarsh", "Nah")).toBeInTheDocument();
    refuse();

    expect(await screen.findByText("Failed to set preference")).toBeVisible();
    expect(await preferenceOf("Saltmarsh", "Yah")).toBeInTheDocument();
  });

  it("rates every selected track together", async () => {
    installAlbum(LOW_WATER);
    renderAlbum();
    await user.click(
      await screen.findByLabelText("Select all rows on this page"),
    );
    expect(screen.getByText("2 selected")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Set preference" }));
    await user.click(
      await screen.findByRole("menuitemradio", { name: /^Star/ }),
    );

    await waitFor(async () => {
      expect(await preferenceOf("Kelp", "Star")).toBeInTheDocument();
      expect(await preferenceOf("Saltmarsh", "Star")).toBeInTheDocument();
      expect(screen.queryByText("2 selected")).not.toBeInTheDocument();
    });
  });
});
