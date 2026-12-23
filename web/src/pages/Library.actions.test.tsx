/** What a curator does to tracks without leaving the Library. */
import { HttpResponse, http } from "msw";
import { Route, Routes } from "react-router";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { LibraryTrackSchema } from "#/api/generated/model";
import { Toaster } from "#/components/ui/sonner";
import {
  makeLibraryTrack,
  makePlaylistDetail,
  makePlaylistSummary,
} from "#/test/factories";
import { server } from "#/test/setup";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
  within,
} from "#/test/test-utils";

import { Library } from "./Library";
import { TrackDetail } from "./TrackDetail";

const KELP = makeLibraryTrack({ id: "kelp", title: "Kelp", tags: ["autumn"] });
const PINE = makeLibraryTrack({ id: "pine", title: "Pine", preference: "yah" });
const RUST = makeLibraryTrack({
  id: "rust",
  title: "Rust",
  preference: "star",
});

const failed = () =>
  HttpResponse.json(
    { error: { code: "NOT_FOUND", message: "No such track" } },
    { status: 404 },
  );

type Change = { track_id: string; state: LibraryTrackSchema["preference"] };

/** A library that keeps what is written to it. Returns the preference writes. */
function installLibrary(...initial: LibraryTrackSchema[]) {
  const tracks = new Map(initial.map((track) => [track.id, track]));
  const writes: Change[][] = [];
  const edit = (id: unknown, change: Partial<LibraryTrackSchema>) => {
    const track = tracks.get(String(id));
    if (track) tracks.set(track.id, { ...track, ...change });
  };
  const tagsOf = (id: unknown) => tracks.get(String(id))?.tags ?? [];

  server.use(
    http.get("*/api/v1/tracks", ({ request }) => {
      const query = new URL(request.url).searchParams;
      const preference = query.get("preference");
      const tag = query.get("tag");
      const data = [...tracks.values()].filter(
        (track) =>
          (!preference || track.preference === preference) &&
          (!tag || track.tags?.includes(tag)),
      );
      return HttpResponse.json({
        data,
        total: data.length,
        limit: 50,
        offset: 0,
      });
    }),
    http.get("*/api/v1/tracks/:id", ({ params }) =>
      HttpResponse.json({
        ...tracks.get(String(params.id)),
        connector_mappings: [],
        like_status: {},
        play_summary: { total_plays: 0 },
        playlists: [],
      }),
    ),
    http.post("*/api/v1/tracks/preferences/batch", async ({ request }) => {
      const { changes } = (await request.json()) as { changes: Change[] };
      writes.push(changes);
      for (const { track_id, state } of changes) {
        edit(track_id, { preference: state });
      }
      return HttpResponse.json({ changed: changes.length, tracks: [] });
    }),
    http.get("*/api/v1/tags", () => HttpResponse.json([])),
    http.post("*/api/v1/tracks/:id/tags", async ({ params, request }) => {
      const { tag } = (await request.json()) as { tag: string };
      edit(params.id, { tags: [...tagsOf(params.id), tag] });
      return HttpResponse.json(
        { track_id: params.id, tag, changed: true },
        { status: 201 },
      );
    }),
    http.delete("*/api/v1/tracks/:id/tags/:tag", ({ params }) => {
      edit(params.id, {
        tags: tagsOf(params.id).filter((tag) => tag !== params.tag),
      });
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return writes;
}

const user = userEvent.setup();

async function openLibrary(url = "/library") {
  renderWithProviders(
    <>
      <Routes>
        <Route path="/library" element={<Library />} />
        <Route path="/library/:id" element={<TrackDetail />} />
        <Route path="/playlists/:id" element={<h1>Playlist page</h1>} />
      </Routes>
      <Toaster />
    </>,
    { routerProps: { initialEntries: [url] } },
  );
  await screen.findAllByRole("button", { name: /^Preference for/ });
}

const preferenceButton = (title: string, state: string) =>
  screen.findByRole("button", { name: `Preference for ${title}: ${state}` });

async function setPreference(title: string, from: string, to: RegExp) {
  await user.click(await preferenceButton(title, from));
  await user.click(await screen.findByRole("menuitemradio", { name: to }));
}

async function pickRowAction(title: string, item: string) {
  await user.click(
    screen.getByRole("button", { name: `More actions for ${title}` }),
  );
  await user.click(await screen.findByRole("menuitem", { name: item }));
  return within(await screen.findByRole("dialog"));
}

async function addTag(dialog: ReturnType<typeof within>, tag: string) {
  await user.type(dialog.getByPlaceholderText("Add a tag…"), tag);
  await user.click(await dialog.findByText(tag));
}

/** The tags that a dialog shows, in order. */
const tagsIn = (dialog: ReturnType<typeof within>) =>
  dialog
    .queryAllByRole("button", { name: /^Remove / })
    .map((chip: HTMLElement) =>
      chip.getAttribute("aria-label")?.replace("Remove ", ""),
    );

const undo = async () =>
  user.click(await screen.findByRole("button", { name: "Undo" }));

const selectAll = () =>
  user.click(
    screen.getByRole("checkbox", { name: "Select all rows on this page" }),
  );

afterEach(() => {
  toast.dismiss();
});

describe("Library — preference in the row", () => {
  it("shows the new preference before the server answers, and undoes it", async () => {
    const writes = installLibrary(KELP);
    const answer = Promise.withResolvers<void>();
    server.use(
      http.post("*/api/v1/tracks/preferences/batch", async () => {
        await answer.promise;
        // Falls through to the library above.
      }),
    );
    await openLibrary();

    await setPreference("Kelp", "not set", /^Star/);

    expect(await preferenceButton("Kelp", "Star")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
    answer.resolve();
    expect(await screen.findByText("Kelp set to Star")).toBeInTheDocument();
    await undo();
    expect(await preferenceButton("Kelp", "not set")).toBeInTheDocument();
    expect(writes).toEqual([
      [{ track_id: "kelp", state: "star" }],
      [{ track_id: "kelp", state: null }],
    ]);
    expect(screen.queryByText("Failed to set preference")).toBeNull();
  });

  it("clears a preference", async () => {
    const writes = installLibrary(PINE);
    await openLibrary();

    await user.click(await preferenceButton("Pine", "Yah"));
    await user.click(
      await screen.findByRole("menuitem", { name: "Clear preference" }),
    );

    expect(await preferenceButton("Pine", "not set")).toBeInTheDocument();
    expect(
      await screen.findByText("Preference cleared for Pine"),
    ).toBeInTheDocument();
    expect(writes).toEqual([[{ track_id: "pine", state: null }]]);
  });

  it("goes back when the write fails, and offers no Undo", async () => {
    installLibrary(PINE);
    server.use(http.post("*/api/v1/tracks/preferences/batch", failed));
    await openLibrary();

    await setPreference("Pine", "Yah", /^Nah/);

    expect(
      await screen.findByText("Failed to set preference"),
    ).toBeInTheDocument();
    expect(await preferenceButton("Pine", "Yah")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
  });

  it("keeps a second change on screen while the first one's refresh lands", async () => {
    installLibrary(KELP, PINE);
    const answers = [
      Promise.withResolvers<void>(),
      Promise.withResolvers<void>(),
    ];
    let saves = 0;
    let reads = 0;
    server.use(
      http.post("*/api/v1/tracks/preferences/batch", async () => {
        saves += 1;
        await answers[saves - 1].promise;
      }),
      http.get("*/api/v1/tracks", () => {
        reads += 1;
      }),
    );
    await openLibrary();

    await setPreference("Kelp", "not set", /^Star/);
    await setPreference("Pine", "Yah", /^Nah/);
    answers[0].resolve();
    await waitFor(() => expect(saves).toBe(2));
    // Any refresh that the first save started has the time to land.
    await new Promise((resolve) => setTimeout(resolve, 200));

    expect(await preferenceButton("Pine", "Nah")).toBeInTheDocument();
    expect(await preferenceButton("Kelp", "Star")).toBeInTheDocument();
    expect(reads).toBe(1);
    answers[1].resolve();
    await waitFor(() => expect(reads).toBe(2));
    expect(await preferenceButton("Pine", "Nah")).toBeInTheDocument();
  });

  it("undoes to the last saved preference, not to one that failed", async () => {
    const writes = installLibrary(PINE);
    const first = Promise.withResolvers<void>();
    let saves = 0;
    server.use(
      http.post("*/api/v1/tracks/preferences/batch", async () => {
        saves += 1;
        if (saves > 1) return undefined;
        await first.promise;
        return failed();
      }),
    );
    await openLibrary();

    await setPreference("Pine", "Yah", /^Star/);
    await setPreference("Pine", "Star", /^Nah/);
    first.resolve();
    await screen.findByText("Pine set to Nah");
    await undo();

    expect(await preferenceButton("Pine", "Yah")).toBeInTheDocument();
    expect(writes.at(-1)).toEqual([{ track_id: "pine", state: "yah" }]);
  });

  it("undoes a change that took the last row out of the list", async () => {
    installLibrary(RUST, KELP);
    await openLibrary("/library?preference=star");

    await setPreference("Rust", "Star", /^Nah/);
    expect(await screen.findByText("No matching tracks")).toBeInTheDocument();
    await undo();

    expect(await preferenceButton("Rust", "Star")).toBeInTheDocument();
  });
});

describe("Library — a page that is not there", () => {
  /** 51 starred tracks, where Pine is the 51st. Page 1 holds one, for speed. */
  function installTwoPages() {
    let secondPage = [{ ...PINE, preference: "star" as const }];
    server.use(
      http.get("*/api/v1/tracks", ({ request }) => {
        const query = new URL(request.url).searchParams;
        const cursor = query.get("cursor");
        const offset = Number(query.get("offset"));
        const isFirst = cursor === null && offset === 0;
        return HttpResponse.json({
          data: isFirst
            ? [RUST]
            : cursor === "page-2" || offset === 50
              ? secondPage
              : [],
          // As the API does, a page asked for by cursor reports no total.
          total: cursor === null ? 50 + secondPage.length : null,
          limit: 50,
          offset,
          next_cursor: isFirst && secondPage.length > 0 ? "page-2" : null,
        });
      }),
      http.post("*/api/v1/tracks/preferences/batch", async ({ request }) => {
        const { changes } = (await request.json()) as { changes: Change[] };
        secondPage =
          changes[0].state === "star" ? [{ ...PINE, preference: "star" }] : [];
        return HttpResponse.json({ changed: 1, tracks: [] });
      }),
    );
  }

  it("goes back a page when its last track leaves, and finds the track again after Undo", async () => {
    installTwoPages();
    await openLibrary("/library?preference=star");
    await user.click(screen.getByLabelText("Go to next page"));

    await setPreference("Pine", "Star", /^Nah/);

    expect(
      await screen.findByRole("link", { name: "Rust" }),
    ).toBeInTheDocument();
    expect(screen.queryByText("No matching tracks")).toBeNull();
    // 50 tracks fit on one page.
    await waitFor(() =>
      expect(screen.queryByLabelText("Go to next page")).toBeNull(),
    );
    await undo();
    await user.click(await screen.findByLabelText("Go to next page"));
    expect(
      await screen.findByRole("link", { name: "Pine" }),
    ).toBeInTheDocument();
  });

  it("opens the last page for a link past the end", async () => {
    installTwoPages();
    await openLibrary("/library?preference=star&page=99");

    expect(screen.getByRole("link", { name: "Pine" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Rust" })).toBeNull();
  });
});

describe("Library — selected tracks", () => {
  it("sets one preference on all, and undoes to what each track had", async () => {
    const writes = installLibrary(KELP, PINE, RUST);
    await openLibrary();
    await selectAll();

    await user.click(screen.getByRole("button", { name: "Set preference" }));
    await user.click(
      await screen.findByRole("menuitemradio", { name: /^Star/ }),
    );

    // Rust has its star already, so there is nothing to change or to undo.
    expect(await screen.findByText("2 tracks set to Star")).toBeInTheDocument();
    expect(screen.queryByText("3 selected")).not.toBeInTheDocument();
    await undo();
    expect(await preferenceButton("Kelp", "not set")).toBeInTheDocument();
    expect(await preferenceButton("Pine", "Yah")).toBeInTheDocument();
    expect(await preferenceButton("Rust", "Star")).toBeInTheDocument();
    expect(writes.at(-1)).toEqual([
      { track_id: "kelp", state: null },
      { track_id: "pine", state: "yah" },
    ]);
  });

  it("writes nothing when every track has the preference already", async () => {
    const writes = installLibrary(RUST);
    await openLibrary();
    await selectAll();
    const setAll = async (name: RegExp) => {
      await user.click(screen.getByRole("button", { name: "Set preference" }));
      await user.click(await screen.findByRole("menuitemradio", { name }));
    };

    await setAll(/^Star/);
    await setAll(/^Nah/);

    expect(await screen.findByText("Rust set to Nah")).toBeInTheDocument();
    expect(writes).toEqual([[{ track_id: "rust", state: "nah" }]]);
  });

  it("files them in a playlist, then clears the selection", async () => {
    installLibrary(KELP, PINE);
    let added: unknown;
    server.use(
      http.get("*/api/v1/playlists", () =>
        HttpResponse.json({
          data: [makePlaylistSummary({ id: "p1", name: "Late Night" })],
          total: 1,
          limit: 20,
          offset: 0,
        }),
      ),
      http.post("*/api/v1/playlists/p1/tracks", async ({ request }) => {
        added = await request.json();
        return HttpResponse.json(
          makePlaylistDetail({ id: "p1", name: "Late Night" }),
        );
      }),
    );
    await openLibrary();
    await selectAll();

    await user.click(screen.getByRole("button", { name: "Add to playlist" }));
    await user.click(await screen.findByRole("option", { name: /Late Night/ }));

    expect(
      await screen.findByText("Added 2 tracks to Late Night"),
    ).toBeInTheDocument();
    expect(added).toEqual({ track_ids: ["kelp", "pine"] });
    await waitFor(() =>
      expect(screen.queryByText("2 selected")).not.toBeInTheDocument(),
    );
    await user.click(screen.getByRole("button", { name: "View playlist" }));
    expect(
      screen.getByRole("heading", { name: "Playlist page" }),
    ).toBeInTheDocument();
  });
});

describe("Library — a slow add to a playlist", () => {
  it("leaves the dialog that was opened since alone", async () => {
    installLibrary(KELP, PINE);
    const answer = Promise.withResolvers<void>();
    server.use(
      http.get("*/api/v1/playlists", () =>
        HttpResponse.json({
          data: [makePlaylistSummary({ id: "p1", name: "Late Night" })],
          total: 1,
          limit: 20,
          offset: 0,
        }),
      ),
      http.post("*/api/v1/playlists/p1/tracks", async () => {
        await answer.promise;
        return HttpResponse.json(makePlaylistDetail({ name: "Late Night" }));
      }),
    );
    await openLibrary();

    await pickRowAction("Kelp", "Add to playlist…");
    await user.click(await screen.findByRole("option", { name: /Late Night/ }));
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await pickRowAction("Pine", "Edit tags…");
    answer.resolve();

    await screen.findByText("Added Kelp to Late Night");
    expect(
      screen.getByRole("dialog", { name: "Edit tags" }),
    ).toBeInTheDocument();
  });
});

describe("Library — tags in the row", () => {
  it("adds a tag from the row menu, and undoes it", async () => {
    installLibrary(KELP);
    await openLibrary();
    const dialog = await pickRowAction("Kelp", "Edit tags…");

    await addTag(dialog, "low tide");

    expect(
      await screen.findByText("Added low tide to Kelp"),
    ).toBeInTheDocument();
    expect(
      dialog.getByRole("button", { name: "Remove low tide" }),
    ).toBeInTheDocument();
    await undo();
    await waitFor(() =>
      expect(
        dialog.queryByRole("button", { name: "Remove low tide" }),
      ).not.toBeInTheDocument(),
    );
    expect(
      dialog.getByRole("button", { name: "Remove autumn" }),
    ).toBeInTheDocument();
  });

  it("shows a new tag in the saved spelling at once, and takes it back when refused", async () => {
    installLibrary(KELP);
    const answer = Promise.withResolvers<Response>();
    server.use(http.post("*/api/v1/tracks/:id/tags", () => answer.promise));
    await openLibrary();
    const dialog = await pickRowAction("Kelp", "Edit tags…");

    await addTag(dialog, "Low Tide");

    expect(
      await dialog.findByRole("button", { name: "Remove low tide" }),
    ).toBeInTheDocument();
    expect(tagsIn(dialog)).toEqual(["autumn", "low tide"]);
    answer.resolve(failed());
    expect(await screen.findByText("Failed to add tag")).toBeInTheDocument();
    expect(tagsIn(dialog)).toEqual(["autumn"]);
    expect(screen.queryByText("Something went wrong")).toBeNull();
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
  });

  it("removes a tag at once, and brings it back when refused", async () => {
    installLibrary({ ...KELP, tags: ["autumn", "low tide"] });
    const answer = Promise.withResolvers<Response>();
    server.use(
      http.delete("*/api/v1/tracks/:id/tags/:tag", () => answer.promise),
    );
    await openLibrary();
    const dialog = await pickRowAction("Kelp", "Edit tags…");

    await user.click(dialog.getByRole("button", { name: "Remove autumn" }));

    await waitFor(() => expect(tagsIn(dialog)).toEqual(["low tide"]));
    answer.resolve(failed());
    expect(await screen.findByText("Failed to remove tag")).toBeInTheDocument();
    expect(tagsIn(dialog)).toEqual(["autumn", "low tide"]);
  });

  it("offers no Undo for a tag that the track had already", async () => {
    // The tag was added on another device. An Undo would remove that one.
    installLibrary(KELP);
    server.use(
      http.post("*/api/v1/tracks/:id/tags", () =>
        HttpResponse.json(
          { track_id: "kelp", tag: "low tide", changed: false },
          { status: 201 },
        ),
      ),
    );
    await openLibrary();
    const dialog = await pickRowAction("Kelp", "Edit tags…");
    await addTag(dialog, "low tide");

    // The refresh after the write shows the tags that the library has.
    await dialog.findByRole("button", { name: "Remove low tide" });
    await waitFor(() => expect(tagsIn(dialog)).toEqual(["autumn"]));

    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
  });

  it("reports a failed Undo once, and keeps the tag", async () => {
    installLibrary(KELP);
    server.use(http.delete("*/api/v1/tracks/:id/tags/:tag", failed));
    await openLibrary();
    const dialog = await pickRowAction("Kelp", "Edit tags…");
    await addTag(dialog, "low tide");

    await undo();

    expect(await screen.findByText("Couldn't undo")).toBeInTheDocument();
    expect(screen.getAllByText("No such track")).toHaveLength(1);
    expect(tagsIn(dialog)).toEqual(["autumn", "low tide"]);
  });

  it("stays open, and can undo, when a removal takes the track out of the list", async () => {
    installLibrary(KELP);
    await openLibrary("/library?tag=autumn");
    const dialog = await pickRowAction("Kelp", "Edit tags…");

    await user.click(dialog.getByRole("button", { name: "Remove autumn" }));
    expect(await screen.findByText("No matching tracks")).toBeInTheDocument();
    expect(
      dialog.queryByRole("button", { name: "Remove autumn" }),
    ).not.toBeInTheDocument();
    await undo();

    expect(
      await dialog.findByRole("button", { name: "Remove autumn" }),
    ).toBeInTheDocument();
  });

  it("undoes one track's tag without showing it on the track being edited", async () => {
    installLibrary(KELP, PINE);
    const answer = Promise.withResolvers<void>();
    server.use(
      http.post("*/api/v1/tracks/:id/tags", async () => {
        await answer.promise;
      }),
    );
    await openLibrary();
    const kelp = await pickRowAction("Kelp", "Edit tags…");
    await user.click(kelp.getByRole("button", { name: "Remove autumn" }));
    await screen.findByText("Removed autumn from Kelp");
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    const pine = await pickRowAction("Pine", "Edit tags…");
    await undo();
    await screen.findByText("Undoing…");
    expect(pine.queryByRole("button", { name: "Remove autumn" })).toBeNull();

    answer.resolve();
    expect(await screen.findByText("Undone")).toBeInTheDocument();
    expect(pine.queryByRole("button", { name: "Remove autumn" })).toBeNull();
  });

  it("gives the focus back to the row's menu button on Escape", async () => {
    installLibrary(KELP);
    await openLibrary();
    await pickRowAction("Kelp", "Edit tags…");

    await user.keyboard("{Escape}");

    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "More actions for Kelp" }),
      ).toHaveFocus(),
    );
  });
});

describe("Library — keeping your place", () => {
  it("returns from a track to the same filters and sort", async () => {
    installLibrary(KELP, RUST);
    await openLibrary("/library?preference=star&sort=title_asc");

    await user.click(screen.getByRole("link", { name: "Rust" }));
    await user.click(await screen.findByRole("link", { name: "Library" }));

    expect(await screen.findByText("Preference: Star")).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: /Title/ })).toHaveAttribute(
      "aria-sort",
      "ascending",
    );
    expect(screen.queryByRole("link", { name: "Kelp" })).toBeNull();
  });

  it("keeps the loaded rows when a refresh fails", async () => {
    installLibrary(KELP);
    await openLibrary();
    let refreshes = 0;
    server.use(
      http.get("*/api/v1/tracks", () => {
        refreshes += 1;
        return HttpResponse.json(
          { error: { code: "INTERNAL_ERROR", message: "Down" } },
          { status: 500 },
        );
      }),
    );

    // A saved change refreshes the list.
    await setPreference("Kelp", "not set", /^Star/);
    await screen.findByText("Kelp set to Star");
    await waitFor(() => expect(refreshes).toBe(1));

    expect(screen.getByRole("link", { name: "Kelp" })).toBeInTheDocument();
    expect(screen.queryByText("Failed to load tracks")).toBeNull();
  });
});

describe("Library — on a phone", () => {
  beforeEach(() => {
    vi.stubGlobal(
      "ResizeObserver",
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
  });
  afterEach(() => vi.unstubAllGlobals());

  it("gives each card the preference control and the row menu", async () => {
    // jsdom measures every box as 0 wide, so the list shows as cards.
    const writes = installLibrary(KELP);
    await openLibrary();
    expect(screen.queryByRole("table")).toBeNull();

    await setPreference("Kelp", "not set", /^Hmm/);
    expect(await screen.findByText("Kelp set to Hmm")).toBeInTheDocument();
    expect(writes).toEqual([[{ track_id: "kelp", state: "hmm" }]]);

    const dialog = await pickRowAction("Kelp", "Edit tags…");
    expect(
      dialog.getByRole("button", { name: "Remove autumn" }),
    ).toBeInTheDocument();
  });

  it("returns from a card's track to the same filters", async () => {
    installLibrary(KELP, RUST);
    await openLibrary("/library?preference=star");

    await user.click(screen.getByRole("link", { name: "Rust" }));

    expect(
      await screen.findByRole("link", { name: "Library" }),
    ).toHaveAttribute("href", "/library?preference=star");
  });
});
