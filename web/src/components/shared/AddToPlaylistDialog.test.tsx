import { HttpResponse, http } from "msw";
import { toast } from "sonner";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Toaster } from "#/components/ui/sonner";
import {
  makePlaylistDetail,
  makePlaylistEntries,
  makePlaylistSummary,
} from "#/test/factories";
import { server } from "#/test/setup";
import { renderWithProviders, screen, userEvent } from "#/test/test-utils";

import { AddToPlaylistDialog } from "./AddToPlaylistDialog";

/** The playlists on the server, by name. A new one is added to the end. */
function installPlaylists(...names: string[]) {
  const added: [name: string, body: unknown][] = [];
  server.use(
    http.get("*/api/v1/playlists", ({ request }) => {
      const q = new URL(request.url).searchParams.get("q")?.toLowerCase() ?? "";
      const data = names
        .filter((name) => name.toLowerCase().includes(q))
        .map((name) => makePlaylistSummary({ id: name, name }));
      return HttpResponse.json({
        data,
        total: data.length,
        limit: 20,
        offset: 0,
      });
    }),
    http.post("*/api/v1/playlists", async ({ request }) => {
      const { name } = (await request.json()) as { name: string };
      names.push(name);
      return HttpResponse.json(makePlaylistDetail({ id: name, name }), {
        status: 201,
      });
    }),
    http.post("*/api/v1/playlists/:id/tracks", async ({ params, request }) => {
      const name = decodeURIComponent(String(params.id));
      added.push([name, await request.json()]);
      return HttpResponse.json(makePlaylistDetail({ id: name, name }));
    }),
  );
  return { names, added };
}

const KELP = { id: "kelp", title: "Kelp" };

function open() {
  const onOpenChange = vi.fn();
  renderWithProviders(
    <>
      <AddToPlaylistDialog open onOpenChange={onOpenChange} tracks={[KELP]} />
      <Toaster />
    </>,
  );
  return onOpenChange;
}

const input = () => screen.getByPlaceholderText(/Find a playlist/);

afterEach(() => {
  toast.dismiss();
});

describe("AddToPlaylistDialog", () => {
  it("offers playlists before a search, and adds to the one picked", async () => {
    const { added } = installPlaylists("Low Tide", "Commute");
    const onOpenChange = open();

    await userEvent.click(
      await screen.findByRole("option", { name: /Commute/ }),
    );

    expect(
      await screen.findByText("Added Kelp to Commute"),
    ).toBeInTheDocument();
    expect(added).toEqual([["Commute", { track_ids: ["kelp"] }]]);
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("makes a playlist from the typed name when none has it", async () => {
    const { names, added } = installPlaylists("Low Tide");
    open();
    await screen.findByRole("option", { name: /Low Tide/ });

    await userEvent.type(input(), " Low ");
    expect(
      await screen.findByRole("option", { name: "New playlist Low" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("option", { name: /Low Tide/ }),
    ).toBeInTheDocument();
    await userEvent.type(input(), "Ebb");
    await userEvent.click(
      await screen.findByRole("option", { name: "New playlist Low Ebb" }),
    );

    expect(
      await screen.findByText("Added Kelp to Low Ebb"),
    ).toBeInTheDocument();
    expect(names).toEqual(["Low Tide", "Low Ebb"]);
    expect(added).toEqual([["Low Ebb", { track_ids: ["kelp"] }]]);
  });

  it("does not offer a second playlist of the same name", async () => {
    const { names } = installPlaylists("Low Tide");
    open();
    await screen.findByRole("option", { name: /Low Tide/ });

    names.push("Low Tide Live");
    await userEvent.type(input(), "low tide");

    // This one is only in the answer to the full name, so the search is done.
    await screen.findByRole("option", { name: /Low Tide Live/ });
    expect(screen.queryByRole("option", { name: /New playlist/ })).toBeNull();
  });

  it("says when the track was already there", async () => {
    installPlaylists("Low Tide");
    const [first, second] = makePlaylistEntries([
      { title: "Kelp", artist: "A" },
      { title: "Kelp", artist: "A" },
    ]);
    server.use(
      http.post("*/api/v1/playlists/:id/tracks", () =>
        HttpResponse.json(
          makePlaylistDetail({
            name: "Low Tide",
            entries: [first, second].map((entry) => ({
              ...entry,
              track: { ...entry.track, id: "kelp" },
            })),
          }),
        ),
      ),
    );
    open();

    await userEvent.click(
      await screen.findByRole("option", { name: /Low Tide/ }),
    );

    expect(
      await screen.findByText(
        "It was already there, so it's now in the playlist more than once.",
      ),
    ).toBeInTheDocument();
  });

  it("stays open with the new playlist to pick when only the add fails", async () => {
    installPlaylists();
    server.use(
      http.post("*/api/v1/playlists/:id/tracks", () =>
        HttpResponse.json(
          { error: { code: "NOT_FOUND", message: "Track not found" } },
          { status: 404 },
        ),
      ),
    );
    const onOpenChange = open();

    await userEvent.type(input(), "Ebb");
    await userEvent.click(
      await screen.findByRole("option", { name: "New playlist Ebb" }),
    );

    expect(
      await screen.findByText("Failed to add to playlist"),
    ).toBeInTheDocument();
    expect(await screen.findByRole("option", { name: /^Ebb/ })).toBeEnabled();
    expect(onOpenChange).not.toHaveBeenCalled();
  });
});
