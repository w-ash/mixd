/**
 * Component tests for the manual playlist track-editing surface (v0.8.11).
 *
 * Driven through the full PlaylistDetail page so the tracks query cache (which
 * the editor mutates optimistically) actually feeds the rendered list. A real
 * <Toaster /> is mounted so the deferred-commit "Undo" action is clickable.
 *
 * Drag isn't simulated here: dnd-kit needs a real layout, so
 * e2e/playlist-edit.spec.ts covers it.
 */
import { act } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { Route, Routes } from "react-router";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PlaylistTrackEditor } from "#/components/playlist/PlaylistTrackEditor";
import { Toaster } from "#/components/ui/sonner";
import { PlaylistDetail } from "#/pages/PlaylistDetail";
import { makePlaylistDetail, makePlaylistEntries } from "#/test/factories";
import { server } from "#/test/setup";
import {
  createTestQueryClient,
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
} from "#/test/test-utils";

// Toasts outlive the test that shows them, and count down on this clock.
beforeEach(() => vi.useFakeTimers({ shouldAdvanceTime: true }));
afterEach(async () => {
  toast.dismiss();
  await passTime(1_000);
  vi.useRealTimers();
});
const passTime = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
const setup = () => userEvent.setup({ advanceTimers: vi.advanceTimersByTime });

const PLAYLIST_ID = "019d0000-0000-7000-8000-000000000001";

const noop = () => false;

const refusedWith = (status: number, code: string) =>
  HttpResponse.json({ error: { code, message: "No" } }, { status });

/** An API that keeps the playlist's entries, and logs each write. */
function installPlaylist(titles: string) {
  const state = {
    rows: makePlaylistEntries(
      [...titles].map((letter) => ({
        title: `Track ${letter}`,
        artist: "Artist",
      })),
    ),
    /** "delete AB" or "order BCA", as each request arrives. */
    writes: [] as string[],
    /** Runs before a write is answered. Return a response to refuse it. */
    beforeAnswer: async (): Promise<Response | undefined> => undefined,
  };
  const named = (ids: string[]) =>
    ids
      .map((id) => all.find((row) => row.id === id)?.track.title.slice(-1))
      .join("");
  const all = state.rows;
  server.use(
    http.get("*/api/v1/playlists/:id", () =>
      HttpResponse.json(makePlaylistDetail({ id: PLAYLIST_ID })),
    ),
    http.get("*/api/v1/playlists/:id/links", () => HttpResponse.json([])),
    http.get("*/api/v1/playlists/:id/tracks", () =>
      HttpResponse.json({
        data: state.rows,
        total: state.rows.length,
        limit: 50,
        offset: 0,
      }),
    ),
    http.patch("*/api/v1/playlists/:id/tracks/reorder", async ({ request }) => {
      const { entry_ids } = (await request.json()) as {
        entry_ids: string[];
      };
      state.writes.push(`order ${named(entry_ids)}`);
      const refusal = await state.beforeAnswer();
      if (refusal) return refusal;
      state.rows = entry_ids.flatMap(
        (id) => all.find((row) => row.id === id) ?? [],
      );
      return HttpResponse.json(makePlaylistDetail({ id: PLAYLIST_ID }));
    }),
    http.delete("*/api/v1/playlists/:id/tracks", async ({ request }) => {
      const { entry_ids } = (await request.json()) as { entry_ids: string[] };
      state.writes.push(`delete ${named(entry_ids)}`);
      const refusal = await state.beforeAnswer();
      if (refusal) return refusal;
      if (entry_ids.some((id) => !state.rows.some((row) => row.id === id))) {
        return refusedWith(404, "NOT_FOUND");
      }
      state.rows = state.rows.filter((row) => !entry_ids.includes(row.id));
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return state;
}

/** The titles on screen from top to bottom, as "ABC". */
const shown = () =>
  screen
    .queryAllByRole("link", { name: /^Track /, hidden: true })
    .map((link) => link.textContent?.slice(-1))
    .join("");

/** The numbers beside the rows, from top to bottom. */
const numbers = () =>
  screen
    .getAllByRole<HTMLTableRowElement>("row")
    .slice(1)
    .map((row) => row.cells[2].textContent);

const button = (name: string) => screen.getByRole("button", { name });

async function chooseFromMenu(
  user: ReturnType<typeof setup>,
  title: string,
  item: string | RegExp,
) {
  await user.click(button(`More actions for ${title}`));
  await user.click(await screen.findByRole("menuitem", { name: item }));
}

function renderPage(queryClient = createTestQueryClient()) {
  return renderWithProviders(
    <>
      <Routes>
        <Route path="playlists/:id" element={<PlaylistDetail />} />
      </Routes>
      <Toaster />
    </>,
    {
      queryClient,
      routerProps: { initialEntries: [`/playlists/${PLAYLIST_ID}`] },
    },
  );
}

describe("AddTracksDialog — multi-select add", () => {
  beforeEach(() => void installPlaylist("ABC"));

  it("adds all selected tracks in one POST", async () => {
    const found = [
      {
        id: "019d0000-0000-7000-8000-000000000900",
        title: "Song One",
        artists: [{ name: "New Artist" }],
        album: null,
        duration_ms: 200_000,
        connector_names: [],
      },
      {
        id: "019d0000-0000-7000-8000-000000000901",
        title: "Song Two",
        artists: [{ name: "New Artist" }],
        album: null,
        duration_ms: 210_000,
        connector_names: [],
      },
    ];
    const addBodies: Array<{ track_ids: string[] }> = [];
    server.use(
      http.get("*/api/v1/tracks", () =>
        HttpResponse.json(
          { data: found, total: found.length, limit: 20, offset: 0 },
          { status: 200 },
        ),
      ),
      http.post("*/api/v1/playlists/:id/tracks", async ({ request }) => {
        addBodies.push((await request.json()) as { track_ids: string[] });
        return HttpResponse.json(makePlaylistDetail({ id: PLAYLIST_ID }), {
          status: 200,
        });
      }),
    );
    const user = setup();
    renderPage();

    await user.click(
      await screen.findByRole("button", { name: /add tracks/i }),
    );
    await user.type(
      await screen.findByPlaceholderText(/search your library/i),
      "song",
    );
    await user.click(await screen.findByText("Song One"));
    await user.click(await screen.findByText("Song Two"));
    await user.click(screen.getByRole("button", { name: /add 2 tracks/i }));

    await waitFor(() => expect(addBodies).toHaveLength(1));
    expect(addBodies[0].track_ids).toEqual([found[0].id, found[1].id]);
  });
});

describe("PlaylistTrackEditor — selection reconciles with the live entry set", () => {
  it("prunes a selected entry that disappears from the list", async () => {
    const { rows } = installPlaylist("ABC");
    const user = setup();
    const { rerender } = renderWithProviders(
      <PlaylistTrackEditor entries={rows} onMove={noop} onRemove={noop} />,
    );

    await user.click(
      screen.getByRole("checkbox", { name: /select all tracks/i }),
    );
    expect(screen.getByText("3 selected")).toBeInTheDocument();

    // A background refetch drops Track A. The selection must follow the live
    // set — a stale id would inflate the count and poison the batch DELETE.
    rerender(
      <PlaylistTrackEditor
        entries={rows.slice(1)}
        onMove={noop}
        onRemove={noop}
      />,
    );

    expect(await screen.findByText("2 selected")).toBeInTheDocument();
  });
});

describe("Moving tracks", () => {
  it("sends Alt+Down twice as one order, and one Undo reverses both", async () => {
    const playlist = installPlaylist("ABCD");
    const user = setup();
    renderPage();
    await screen.findByText("Track A");

    act(() => button("Reorder Track A").focus());
    await user.keyboard("{Alt>}{ArrowDown}{ArrowDown}{/Alt}");

    expect(shown()).toBe("BCAD");
    expect(numbers()).toEqual(["1", "2", "3", "4"]);
    expect(button("Reorder Track A")).toHaveFocus();
    await waitFor(() => expect(playlist.writes).toEqual(["order BCAD"]));
    expect(
      await screen.findByText("Track A, position 3 of 4"),
    ).toBeInTheDocument();

    await user.click(button("Undo"));
    await screen.findByText("Undone");
    expect(shown()).toBe("ABCD");
    expect(playlist.writes).toEqual(["order BCAD", "order ABCD"]);
  });

  it("moves from a menu button too, and does not open the menu", async () => {
    installPlaylist("ABC");
    const user = setup();
    renderPage();
    await screen.findByText("Track A");

    act(() => button("More actions for Track C").focus());
    await user.keyboard("{Alt>}{ArrowUp}{/Alt}");

    expect(shown()).toBe("ACB");
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  });

  it("sends nothing when the steps are undone before they are sent", async () => {
    const playlist = installPlaylist("ABC");
    const user = setup();
    renderPage();
    await screen.findByText("Track A");

    act(() => button("Reorder Track A").focus());
    await user.keyboard("{Alt>}{ArrowDown}{/Alt}");
    expect(shown()).toBe("BAC");
    await user.keyboard("{Control>}z{/Control}");
    await screen.findByText("Undone");
    expect(shown()).toBe("ABC");

    // The next write is the first one to arrive.
    await chooseFromMenu(user, "Track C", "Move to top");
    await waitFor(() => expect(playlist.writes).toEqual(["order CAB"]));
  });

  it("collects steps with short pauses into one order, and says the place once", async () => {
    const playlist = installPlaylist("ABCD");
    const user = setup();
    renderPage();
    await screen.findByText("Track D");
    act(() => button("Reorder Track D").focus());

    for (const order of ["ABDC", "ADBC", "DABC"]) {
      await user.keyboard("{Alt>}{ArrowUp}{/Alt}");
      expect(shown()).toBe(order);
      await passTime(300);
    }
    // One more has nowhere to go.
    await user.keyboard("{Alt>}{ArrowUp}{/Alt}");
    expect(screen.queryByText("Track D, position 1 of 4")).toBeNull();

    expect(
      await screen.findByText("Track D, position 1 of 4"),
    ).toBeInTheDocument();
    await waitFor(() => expect(playlist.writes).toEqual(["order DABC"]));
  });

  it("takes the Undo away when the steps end where they began", async () => {
    const playlist = installPlaylist("ABC");
    const user = setup();
    renderPage();
    await screen.findByText("Track A");

    act(() => button("Reorder Track A").focus());
    await user.keyboard("{Alt>}{ArrowDown}{ArrowUp}{/Alt}");
    expect(shown()).toBe("ABC");
    expect(await screen.findByRole("button", { name: "Undo" })).toBeVisible();

    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Undo" })).toBeNull(),
    );
    expect(playlist.writes).toEqual([]);
  });

  it("undoes only the steps on the last track", async () => {
    installPlaylist("ABC");
    const user = setup();
    renderPage();
    await screen.findByText("Track A");

    act(() => button("Reorder Track A").focus());
    await user.keyboard("{Alt>}{ArrowDown}{/Alt}");
    expect(shown()).toBe("BAC");
    // Its step gives the order that the first track's step began with.
    act(() => button("Reorder Track B").focus());
    await user.keyboard("{Alt>}{ArrowDown}{/Alt}");
    expect(shown()).toBe("ABC");
    await passTime(1_000);

    await user.click(await screen.findByRole("button", { name: "Undo" }));
    await screen.findByText("Undone");
    expect(shown()).toBe("BAC");
  });

  it("offers an Undo for a step made right after an Undo", async () => {
    installPlaylist("ABC");
    const user = setup();
    renderPage();
    await screen.findByText("Track A");

    act(() => button("Reorder Track A").focus());
    await user.keyboard("{Alt>}{ArrowDown}{/Alt}");
    await user.keyboard("{Control>}z{/Control}");
    await screen.findByText("Undone");
    await user.keyboard("{Alt>}{ArrowDown}{/Alt}");
    expect(shown()).toBe("BAC");

    await screen.findByText("Moved Track A");
    await user.click(await screen.findByRole("button", { name: "Undo" }));
    await waitFor(() => expect(shown()).toBe("ABC"));
  });

  it("offers an Undo for a step made right after a removal", async () => {
    installPlaylist("ABCD");
    const user = setup();
    renderPage();
    await screen.findByText("Track A");

    act(() => button("Reorder Track A").focus());
    await user.keyboard("{Alt>}{ArrowDown}{/Alt}");
    await user.click(button("Remove Track C"));
    act(() => button("Reorder Track A").focus());
    await user.keyboard("{Alt>}{ArrowDown}{/Alt}");
    expect(shown()).toBe("BDA");

    await screen.findByText("Moved Track A");
    await user.click(await screen.findByRole("button", { name: "Undo" }));
    await screen.findByText("Undone");
    expect(shown()).toBe("BAD");
  });

  it("sends the steps when the page closes, without the pause", async () => {
    const playlist = installPlaylist("ABC");
    const user = setup();
    const { unmount } = renderPage();
    await screen.findByText("Track A");

    act(() => button("Reorder Track A").focus());
    await user.keyboard("{Alt>}{ArrowDown}{/Alt}");
    unmount();
    // Closing the tab drops every timer.
    vi.clearAllTimers();

    await waitFor(() => expect(playlist.writes).toEqual(["order BAC"]));
  });

  it("follows an order made elsewhere after its own move is saved", async () => {
    const playlist = installPlaylist("ABC");
    const [a, b, c] = playlist.rows;
    const queryClient = createTestQueryClient();
    const user = setup();
    renderPage(queryClient);
    await screen.findByText("Track A");

    await chooseFromMenu(user, "Track A", "Move to bottom");
    await waitFor(() => expect(playlist.rows).toEqual([b, c, a]));
    playlist.rows = [a, c, b];
    await act(() => queryClient.invalidateQueries());

    await waitFor(() => expect(shown()).toBe("ACB"));
  });

  it("moves the whole selection together, in its own order", async () => {
    const playlist = installPlaylist("ABCDE");
    const user = setup();
    renderPage();
    await user.click(await screen.findByLabelText("Select Track D"));
    await user.click(screen.getByLabelText("Select Track B"));

    await chooseFromMenu(user, "Track D", "Move 2 tracks to top");

    expect(shown()).toBe("BDACE");
    await waitFor(() => expect(playlist.writes).toEqual(["order BDACE"]));
    expect(screen.getByText("Moved 2 tracks to the top")).toBeInTheDocument();
    expect(
      screen.getByText("2 tracks, from position 1 of 5"),
    ).toBeInTheDocument();
  });

  it("asks again for a position outside the list, then moves there", async () => {
    installPlaylist("ABCD");
    const user = setup();
    renderPage();
    await screen.findByText("Track A");

    await chooseFromMenu(user, "Track A", "Move to position…");
    const field = await screen.findByRole("textbox", { name: "Position" });
    for (const refused of ["0", "5", "1.5", "x"]) {
      await user.clear(field);
      await user.type(field, `${refused}{Enter}`);
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Enter a number from 1 to 4",
      );
    }
    expect(shown()).toBe("ABCD");

    await user.clear(field);
    await user.type(field, "3{Enter}");
    expect(shown()).toBe("BCAD");
    expect(
      await screen.findByText("Moved Track A to position 3"),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(button("More actions for Track A")).toHaveFocus(),
    );
  });

  it("sends nothing for a move that changes nothing", async () => {
    const playlist = installPlaylist("ABC");
    const user = setup();
    renderPage();
    await screen.findByText("Track A");

    await chooseFromMenu(user, "Track A", "Move to top");
    expect(
      await screen.findByText("Track A, position 1 of 3"),
    ).toBeInTheDocument();
    expect(screen.queryByText(/^Moved/)).not.toBeInTheDocument();

    await chooseFromMenu(user, "Track B", "Move to top");
    await waitFor(() => expect(playlist.writes).toEqual(["order BAC"]));
  });

  it("holds the next move until the one before it is saved", async () => {
    const playlist = installPlaylist("ABC");
    const gate = Promise.withResolvers<undefined>();
    playlist.beforeAnswer = () => gate.promise;
    const user = setup();
    renderPage();
    await screen.findByText("Track A");

    await chooseFromMenu(user, "Track A", "Move to bottom");
    await waitFor(() => expect(playlist.writes).toEqual(["order BCA"]));
    await chooseFromMenu(user, "Track B", "Move to bottom");
    expect(shown()).toBe("CAB");
    expect(playlist.writes).toEqual(["order BCA"]);

    gate.resolve(undefined);
    await waitFor(() =>
      expect(playlist.writes).toEqual(["order BCA", "order CAB"]),
    );
    expect(shown()).toBe("CAB");
  });

  it("Undo keeps a track added since the move", async () => {
    const playlist = installPlaylist("ABCD");
    const added = playlist.rows[3];
    playlist.rows = playlist.rows.slice(0, 3);
    const queryClient = createTestQueryClient();
    const user = setup();
    renderPage(queryClient);
    await screen.findByText("Track A");

    await chooseFromMenu(user, "Track A", "Move to bottom");
    await waitFor(() => expect(playlist.rows[2].track.title).toBe("Track A"));
    playlist.rows = [playlist.rows[0], added, ...playlist.rows.slice(1)];
    await act(() => queryClient.invalidateQueries());
    await waitFor(() => expect(shown()).toBe("BDCA"));

    await user.click(button("Undo"));
    await screen.findByText("Undone");
    expect(playlist.writes[1]).toBe("order ABDC");
  });

  it("Undo returns to the last saved order, not to a move that failed", async () => {
    const playlist = installPlaylist("ABCD");
    const failure = Promise.withResolvers<Response>();
    playlist.beforeAnswer = () => failure.promise;
    const user = setup();
    renderPage();
    await screen.findByText("Track A");

    // The second move is made on top of the first, which then fails.
    await chooseFromMenu(user, "Track A", "Move to bottom");
    await chooseFromMenu(user, "Track B", "Move to bottom");
    expect(shown()).toBe("CDAB");
    failure.resolve(refusedWith(400, "BAD_REQUEST"));
    await screen.findByText("Couldn't save the new order — order restored.");
    expect(shown()).toBe("ABCD");

    playlist.beforeAnswer = async () => undefined;
    await chooseFromMenu(user, "Track D", "Move to top");
    await user.click(await screen.findByRole("button", { name: "Undo" }));
    await screen.findByText("Undone");

    expect(shown()).toBe("ABCD");
    expect(playlist.writes).toEqual(["order BCDA", "order DABC", "order ABCD"]);
  });

  it("Undo puts back what is left of a moved block, and says where", async () => {
    const playlist = installPlaylist("ABCD");
    const queryClient = createTestQueryClient();
    const user = setup();
    renderPage(queryClient);
    await user.click(await screen.findByLabelText("Select Track A"));
    await user.click(screen.getByLabelText("Select Track B"));
    await chooseFromMenu(user, "Track A", "Move 2 tracks to bottom");
    await waitFor(() => expect(playlist.writes).toEqual(["order CDAB"]));
    playlist.rows = playlist.rows.filter(
      ({ track }) => track.title !== "Track B",
    );
    await act(() => queryClient.invalidateQueries());
    await waitFor(() => expect(shown()).toBe("CDA"));

    await user.click(button("Undo"));

    expect(
      await screen.findByText("Track A, position 1 of 3"),
    ).toBeInTheDocument();
    await screen.findByText("Undone");
    expect(playlist.writes).toEqual(["order CDAB", "order ACD"]);
  });

  it("says why when the moved track is gone before the Undo", async () => {
    const playlist = installPlaylist("ABC");
    const queryClient = createTestQueryClient();
    const user = setup();
    renderPage(queryClient);
    await screen.findByText("Track A");
    await chooseFromMenu(user, "Track A", "Move to bottom");
    await waitFor(() => expect(playlist.writes).toEqual(["order BCA"]));
    playlist.rows = playlist.rows.slice(0, 2);
    await act(() => queryClient.invalidateQueries());
    await waitFor(() => expect(shown()).toBe("BC"));

    await user.click(button("Undo"));

    expect(
      await screen.findByText("The playlist no longer has what you moved."),
    ).toBeInTheDocument();
    expect(playlist.writes).toEqual(["order BCA"]);
  });

  it("reports a refused Undo once, and can try it again", async () => {
    const playlist = installPlaylist("ABC");
    const user = setup();
    renderPage();
    await screen.findByText("Track A");
    await chooseFromMenu(user, "Track C", "Move to top");
    await waitFor(() => expect(playlist.writes).toEqual(["order CAB"]));
    playlist.beforeAnswer = async () => refusedWith(400, "BAD_REQUEST");

    await user.click(button("Undo"));
    await screen.findByText("Couldn't undo");
    expect(shown()).toBe("CAB");
    expect(screen.queryByText(/^Couldn't save/)).toBeNull();
    expect(screen.queryByText("Something went wrong")).toBeNull();

    playlist.beforeAnswer = async () => undefined;
    await user.click(button("Try again"));
    await screen.findByText("Undone");
    expect(shown()).toBe("ABC");
  });

  it("reports a newer move that a refused Undo drops", async () => {
    const playlist = installPlaylist("ABC");
    const user = setup();
    renderPage();
    await screen.findByText("Track A");
    await chooseFromMenu(user, "Track C", "Move to top");
    await waitFor(() => expect(playlist.writes).toEqual(["order CAB"]));

    const failure = Promise.withResolvers<Response>();
    playlist.beforeAnswer = () => failure.promise;
    await user.click(button("Undo"));
    await chooseFromMenu(user, "Track A", "Move to bottom");
    await screen.findByText("Moved Track A to the bottom");
    failure.resolve(refusedWith(400, "BAD_REQUEST"));

    await screen.findByText("Couldn't save the new order — order restored.");
    await passTime(1_000);
    expect(
      screen.queryByText("Moved Track A to the bottom"),
    ).not.toBeInTheDocument();
    expect(shown()).toBe("CAB");
  });

  it("offers an Undo for steps that go on after a refused save", async () => {
    const playlist = installPlaylist("ABCD");
    const failure = Promise.withResolvers<Response>();
    playlist.beforeAnswer = () => failure.promise;
    const user = setup();
    renderPage();
    await screen.findByText("Track A");
    await chooseFromMenu(user, "Track D", "Move to top");
    act(() => button("Reorder Track A").focus());
    await user.keyboard("{Alt>}{ArrowDown}{/Alt}");
    failure.resolve(refusedWith(400, "BAD_REQUEST"));
    await screen.findByText("Couldn't save the new order — order restored.");
    playlist.beforeAnswer = async () => undefined;

    await user.keyboard("{Alt>}{ArrowDown}{/Alt}");

    expect(shown()).toBe("BACD");
    expect(await screen.findByText("Moved Track A")).toBeInTheDocument();
    await user.click(button("Undo"));
    await screen.findByText("Undone");
    expect(shown()).toBe("ABCD");
  });

  it("scrolls to a row that moved, and not to one that stayed", async () => {
    installPlaylist("ABC");
    const scroll = vi
      .spyOn(Element.prototype, "scrollIntoView")
      .mockImplementation(() => {});
    const user = setup();
    renderPage();
    await screen.findByText("Track A");

    await chooseFromMenu(user, "Track A", "Move to top");
    await user.click(screen.getByLabelText("Select Track C"));
    expect(scroll).not.toHaveBeenCalled();

    await chooseFromMenu(user, "Track B", "Move to top");
    expect(scroll.mock.contexts).toEqual([
      screen.getByLabelText("Select Track B").closest("tr"),
    ]);
    scroll.mockRestore();
  });

  it("reloads the list when the playlist changed under a move", async () => {
    const playlist = installPlaylist("ABC");
    playlist.beforeAnswer = async () => {
      playlist.rows = playlist.rows.slice(0, 2);
      return refusedWith(404, "NOT_FOUND");
    };
    const user = setup();
    renderPage();
    await screen.findByText("Track A");

    await chooseFromMenu(user, "Track C", "Move to top");

    expect(
      await screen.findByText(
        "This playlist changed, so the move wasn't saved.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText("The list now shows the latest version."),
    ).toBeInTheDocument();
    await waitFor(() => expect(shown()).toBe("AB"));
    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: "Undo" }),
      ).not.toBeInTheDocument(),
    );
  });

  it("says why when the playlist changed under an Undo", async () => {
    const playlist = installPlaylist("ABC");
    const user = setup();
    renderPage();
    await screen.findByText("Track A");
    await chooseFromMenu(user, "Track C", "Move to top");
    await waitFor(() => expect(playlist.writes).toEqual(["order CAB"]));
    playlist.beforeAnswer = async () => {
      playlist.rows = playlist.rows.slice(0, 2);
      return refusedWith(404, "NOT_FOUND");
    };

    await user.click(button("Undo"));

    expect(
      await screen.findByText(
        "This playlist changed. The list now shows the latest version.",
      ),
    ).toBeInTheDocument();
    await waitFor(() => expect(shown()).toBe("CA"));
  });
});

describe("Removing tracks", () => {
  it("deletes once, when the Undo is over", async () => {
    const playlist = installPlaylist("ABC");
    const user = setup();
    renderPage();
    await screen.findByText("Track A");

    await user.click(button("Remove Track B"));
    await screen.findByText("Removed Track B");
    await passTime(4_000);
    expect(playlist.writes).toEqual([]);
    await passTime(5_000);
    expect(playlist.writes).toEqual(["delete B"]);

    await passTime(20_000);
    expect(playlist.writes).toEqual(["delete B"]);
    expect(shown()).toBe("AC");
  });

  it("brings the only track back on Ctrl+Z, and never deletes it", async () => {
    const playlist = installPlaylist("A");
    const user = setup();
    renderPage();
    await screen.findByText("Track A");

    await user.click(button("Remove Track A"));
    await screen.findByText("This playlist is empty");
    await user.keyboard("{Control>}z{/Control}");

    await screen.findByText("Track A");
    await passTime(20_000);
    expect(playlist.writes).toEqual([]);
  });

  it("keeps a removed track off a list that is read again", async () => {
    const playlist = installPlaylist("ABC");
    const queryClient = createTestQueryClient();
    const user = setup();
    renderPage(queryClient);
    await screen.findByText("Track A");

    await user.click(button("Remove Track B"));
    playlist.rows = playlist.rows.toReversed();
    await act(() => queryClient.invalidateQueries());

    await waitFor(() => expect(shown()).toBe("CA"));
  });

  it("deletes the rest when one of the tracks is already gone", async () => {
    const playlist = installPlaylist("ABC");
    const user = setup();
    renderPage();
    await user.click(await screen.findByLabelText("Select Track A"));
    await user.click(screen.getByLabelText("Select Track B"));

    await user.click(button("Remove selected"));
    await screen.findByText("Removed 2 tracks");
    playlist.rows = playlist.rows.slice(1);
    await passTime(8_000);

    await waitFor(() =>
      expect(playlist.writes).toEqual(["delete AB", "delete B"]),
    );
    expect(shown()).toBe("C");
    expect(screen.queryByText(/^Couldn't remove/)).not.toBeInTheDocument();
  });

  it("sends nothing for a track that is already gone when the Undo is over", async () => {
    const playlist = installPlaylist("ABC");
    const queryClient = createTestQueryClient();
    const user = setup();
    renderPage(queryClient);
    await screen.findByText("Track A");

    await user.click(button("Remove Track B"));
    playlist.rows = playlist.rows.filter(
      ({ track }) => track.title !== "Track B",
    );
    await act(() => queryClient.invalidateQueries());
    await passTime(8_000);

    expect(shown()).toBe("AC");
    expect(playlist.writes).toEqual([]);
    expect(screen.queryByText(/^Couldn't remove/)).toBeNull();
  });

  it("gives up when the API can't find a track that it still lists", async () => {
    const playlist = installPlaylist("ABC");
    playlist.beforeAnswer = async () => refusedWith(404, "NOT_FOUND");
    const user = setup();
    renderPage();
    await screen.findByText("Track A");

    await user.click(button("Remove Track B"));
    await passTime(8_000);

    await screen.findByText("Couldn't remove — tracks restored.");
    expect(shown()).toBe("ABC");
    expect(playlist.writes).toEqual(["delete B"]);
  });

  it("does not repeat a refused delete, even when the list has changed", async () => {
    const playlist = installPlaylist("ABC");
    const afterwards = playlist.rows.slice(1);
    playlist.beforeAnswer = async () => {
      playlist.rows = afterwards;
      return refusedWith(400, "BAD_REQUEST");
    };
    const user = setup();
    renderPage();
    await user.click(await screen.findByLabelText("Select Track A"));
    await user.click(screen.getByLabelText("Select Track B"));

    await user.click(button("Remove selected"));
    await passTime(8_000);

    await screen.findByText("Couldn't remove — tracks restored.");
    await waitFor(() => expect(shown()).toBe("BC"));
    expect(playlist.writes).toEqual(["delete AB"]);
  });

  it("keeps its Undo when a new name is saved after it", async () => {
    const playlist = installPlaylist("AB");
    const answer = Promise.withResolvers<void>();
    server.use(
      http.patch("*/api/v1/playlists/:id", async () => {
        await answer.promise;
        return HttpResponse.json(makePlaylistDetail({ id: PLAYLIST_ID }));
      }),
    );
    const user = setup();
    renderPage();
    await user.click(
      await screen.findByRole("button", { name: "Test Playlist" }),
    );
    await user.keyboard(" again");

    // The click leaves the field, which saves the name.
    await user.click(button("Remove Track A"));
    answer.resolve();
    await screen.findByRole("button", { name: /^Test Playlist/ });
    await passTime(1_000);
    await user.click(button("Undo"));

    await screen.findByText("Track A");
    await passTime(20_000);
    expect(playlist.writes).toEqual([]);
  });

  it("deletes at once when another removal follows", async () => {
    const playlist = installPlaylist("ABC");
    const user = setup();
    renderPage();
    await screen.findByText("Track A");

    await user.click(button("Remove Track A"));
    await user.click(button("Remove Track B"));

    await waitFor(() => expect(playlist.writes).toEqual(["delete A"]));
  });

  it("deletes once when the page closes before the Undo is over", async () => {
    const playlist = installPlaylist("ABC");
    const user = setup();
    const { unmount } = renderPage();
    await screen.findByText("Track A");

    await user.click(button("Remove Track A"));
    expect(playlist.writes).toEqual([]);
    unmount();

    await waitFor(() => expect(playlist.writes).toEqual(["delete A"]));
    await passTime(20_000);
    expect(playlist.writes).toEqual(["delete A"]);
  });

  it("deletes before a move that follows it", async () => {
    const playlist = installPlaylist("ABC");
    const user = setup();
    renderPage();
    await screen.findByText("Track A");

    await user.click(button("Remove Track B"));
    await chooseFromMenu(user, "Track C", "Move to top");

    await waitFor(() =>
      expect(playlist.writes).toEqual(["delete B", "order CA"]),
    );
    expect(shown()).toBe("CA");
  });

  it("shows the tracks again when the delete fails", async () => {
    const playlist = installPlaylist("ABC");
    playlist.beforeAnswer = async () => refusedWith(400, "BAD_REQUEST");
    const user = setup();
    renderPage();
    await screen.findByText("Track A");

    await user.click(button("Remove Track B"));
    expect(shown()).toBe("AC");
    await passTime(8_000);

    await screen.findByText("Couldn't remove — tracks restored.");
    expect(shown()).toBe("ABC");
  });
});
