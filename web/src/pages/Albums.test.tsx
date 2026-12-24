import { act } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AlbumSummarySchema } from "#/api/generated/model/albumSummarySchema";
import { BackLink } from "#/components/shared/BackLink";
import { makeAlbumSummary, makeArtistSummary } from "#/test/factories";
import { server } from "#/test/setup";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
  within,
} from "#/test/test-utils";

import { Albums } from "./Albums";

const LOW_WATER = makeAlbumSummary({
  id: "low",
  title: "Low Water",
  artists: [{ name: "Halden Fjord", artist_id: "halden" }],
  album_type: "ep",
  release_date: "1997-01-01T00:00:00Z",
  track_count: 4,
  play_count: 1204,
});
const HARBOUR = makeAlbumSummary({
  id: "harbour",
  title: "Harbour Lights",
  artists: [],
  is_various: true,
  track_count: 31,
});

/** Answer `GET /albums`. Returns the query of each request, newest last. */
function overrideAlbums(
  data: AlbumSummarySchema[],
  answer: (query: URLSearchParams) => object = () => ({}),
) {
  const seen: Record<string, string>[] = [];
  server.use(
    http.get("*/api/v1/albums", ({ request }) => {
      const query = new URL(request.url).searchParams;
      seen.push(Object.fromEntries(query));
      return HttpResponse.json({
        data,
        total: data.length,
        limit: 50,
        offset: 0,
        ...answer(query),
      });
    }),
    http.get("*/api/v1/artists/:id", ({ params }) =>
      HttpResponse.json(
        makeArtistSummary({ id: String(params.id), name: "Halden Fjord" }),
      ),
    ),
  );
  return seen;
}

function renderAlbums(url = "/albums") {
  renderWithProviders(
    <Routes>
      <Route path="/albums" element={<Albums />} />
      <Route
        path="/albums/:id"
        element={<BackLink to="/albums">Albums</BackLink>}
      />
    </Routes>,
    { routerProps: { initialEntries: [url] } },
  );
}

const user = userEvent.setup();
afterEach(() => {
  vi.unstubAllEnvs();
  vi.useRealTimers();
});

/** The text of each cell in the row of an album. */
const cellsOf = async (title: string) => {
  const row = (await screen.findByRole("link", { name: title })).closest("tr");
  return within(row as HTMLElement)
    .getAllByRole("cell")
    .map((cell) => cell.textContent);
};

describe("Albums", () => {
  it("fills in what is being looked up, and stops asking when it is there", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const seen = overrideAlbums([LOW_WATER], () =>
      seen.length < 3
        ? {
            data: [{ ...LOW_WATER, album_type: null }],
            details_pending: true,
          }
        : { details_pending: false },
    );
    renderAlbums();
    expect((await cellsOf("Low Water"))[3]).toBe("—");

    await act(() => vi.advanceTimersByTimeAsync(6_000));

    expect((await cellsOf("Low Water"))[3]).toBe("EP");
    await act(() => vi.advanceTimersByTimeAsync(20_000));
    expect(seen).toHaveLength(3);
  });

  it("shows each album's facts, with its own year west of UTC", async () => {
    vi.stubEnv("TZ", "America/Los_Angeles");
    overrideAlbums([LOW_WATER, HARBOUR]);
    renderAlbums();

    expect(await cellsOf("Low Water")).toEqual([
      "",
      "Low Water",
      "Halden Fjord",
      "EP",
      "1997",
      "4",
      "1,204",
    ]);
    expect(await cellsOf("Harbour Lights")).toEqual([
      "",
      "Harbour Lights",
      "Various Artists",
      "—",
      "—",
      "31",
      "—",
    ]);
    expect(screen.getByRole("link", { name: "Low Water" })).toHaveAttribute(
      "href",
      "/albums/low",
    );
    expect(screen.getByRole("link", { name: "Halden Fjord" })).toHaveAttribute(
      "href",
      "/artists/halden",
    );
  });

  it("opens sorted by plays, most first", async () => {
    const seen = overrideAlbums([LOW_WATER]);
    renderAlbums();

    await cellsOf("Low Water");
    expect(seen[0]?.sort).toBe("play_count_desc");
    // The header names what a click would do next.
    expect(
      screen.getByRole("button", { name: "Sort by Plays ascending" }),
    ).toBeInTheDocument();
  });

  it("opens the album from its cover, which only the pointer reaches", async () => {
    overrideAlbums([LOW_WATER]);
    renderAlbums("/albums?q=low");
    const [cell] = within(
      (await screen.findByRole("link", { name: "Low Water" })).closest(
        "tr",
      ) as HTMLElement,
    ).getAllByRole("cell");
    const cover = within(cell).getByRole("link", { hidden: true });
    expect(cover).toHaveAttribute("tabindex", "-1");
    expect(cover).toHaveAttribute("aria-hidden", "true");

    await user.click(cover);

    expect(await screen.findByRole("link", { name: "Albums" })).toHaveAttribute(
      "href",
      "/albums?q=low",
    );
  });

  it("sorts by release date newest first, however often its header is used", async () => {
    const seen = overrideAlbums([LOW_WATER]);
    renderAlbums();
    await screen.findByText("Low Water");
    const header = { name: "Sort by Released descending" };

    await user.click(screen.getByRole("button", header));
    await waitFor(() => expect(seen.at(-1)?.sort).toBe("release_date_desc"));
    await user.click(screen.getByRole("button", header));

    expect(screen.getByRole("button", header).closest("th")).toHaveAttribute(
      "aria-sort",
      "descending",
    );
    expect(seen.map(({ sort }) => sort)).toEqual([
      "play_count_desc",
      "release_date_desc",
    ]);
  });

  it("offers fewer orders in its menu than its headers give", async () => {
    overrideAlbums([LOW_WATER]);
    renderAlbums("/albums?sort=title_desc");
    const menu = await screen.findByRole("combobox", { name: "Sort albums" });
    expect(menu).toHaveTextContent("Sort");

    await user.click(menu);

    const options = await screen.findAllByRole("option");
    expect(options.map((option) => option.textContent)).toEqual([
      "Most plays",
      "Title A–Z",
      "Newest release",
      "Most tracks",
    ]);
  });

  it("ignores a sort in the URL that the API does not serve", async () => {
    const seen = overrideAlbums([LOW_WATER]);
    renderAlbums("/albums?sort=release_date_asc");
    await screen.findByText("Low Water");

    expect(seen[0].sort).toBe("play_count_desc");
  });

  it("names the artist it is narrowed to, and widens again", async () => {
    const seen = overrideAlbums([LOW_WATER]);
    renderAlbums("/albums?artist=halden");

    expect(await screen.findByText("Artist: Halden Fjord")).toBeInTheDocument();
    expect(seen[0].artist_id).toBe("halden");

    await user.click(
      screen.getByRole("button", { name: "Show albums by every artist" }),
    );

    await waitFor(() => expect(seen.at(-1)).not.toHaveProperty("artist_id"));
    expect(screen.queryByText("Artist: Halden Fjord")).not.toBeInTheDocument();
  });

  it("offers the way out of each kind of empty list", async () => {
    const seen = overrideAlbums([]);
    renderAlbums("/albums?q=polka&artist=halden");

    await screen.findByText("No matching albums");
    expect(seen[0]).toMatchObject({ search: "polka", artist_id: "halden" });
    await user.click(screen.getByRole("button", { name: "Clear search" }));

    await screen.findByText("No albums by this artist");
    await user.click(screen.getByRole("button", { name: "Show all albums" }));

    await screen.findByText("No albums yet");
    expect(screen.getByRole("link", { name: "Import Music" })).toHaveAttribute(
      "href",
      "/settings/sync",
    );
  });

  it("keeps the page controls on a page that reports no total", async () => {
    overrideAlbums([LOW_WATER], (query) =>
      query.has("cursor")
        ? { total: null, offset: 50, next_cursor: null }
        : { total: 120, next_cursor: "second" },
    );
    renderAlbums();
    await screen.findByText("Low Water");

    await user.click(screen.getByLabelText("Go to next page"));

    expect(await screen.findByText("51–100 of 120")).toBeInTheDocument();
    expect(screen.getByLabelText("Go to next page")).toBeInTheDocument();
  });

  it("gives an album's page the way back to the list as it was", async () => {
    const seen = overrideAlbums([LOW_WATER]);
    const url = "/albums?q=low&artist=halden&sort=track_count_desc";
    renderAlbums(url);

    await user.click(await screen.findByRole("link", { name: "Low Water" }));
    await user.click(screen.getByRole("link", { name: "Albums" }));

    expect(await screen.findByLabelText("Search albums")).toHaveValue("low");
    expect(seen.at(-1)).toMatchObject({
      search: "low",
      artist_id: "halden",
      sort: "track_count_desc",
    });
  });
});
