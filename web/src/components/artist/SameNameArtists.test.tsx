import { HttpResponse, http } from "msw";
import { toast } from "sonner";
import { afterEach, describe, expect, it } from "vitest";

import type { ArtistDetailSchema } from "#/api/generated/model/artistDetailSchema";
import type { ComparedArtistSchema } from "#/api/generated/model/comparedArtistSchema";
import { Toaster } from "#/components/ui/sonner";
import { makeArtistSummary } from "#/test/factories";
import { server } from "#/test/setup";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
} from "#/test/test-utils";

import { SameNameArtists } from "./SameNameArtists";

const STRAY: ComparedArtistSchema = {
  id: "stray",
  name: "Meridian",
  disambiguation: null,
  track_count: 1,
  play_count: 0,
  example_title: "Slow Tide",
  decided_by: null,
};

function renderSection(lists: Pick<ArtistDetailSchema, "includes" | "others">) {
  return renderWithProviders(
    <>
      <SameNameArtists
        artist={{
          ...makeArtistSummary({ id: "duo", name: "Meridian" }),
          details_pending: false,
          ...lists,
        }}
      />
      <Toaster />
    </>,
  );
}

/** What the server gives back for an answer: also a pair that nobody clicked. */
const REPLACED = {
  replaced: [
    { artist_id: "duo", other_id: "stray", said: null },
    {
      artist_id: "duo",
      other_id: "trio",
      said: { same: true, answered_at: "2026-12-01T08:00:00Z" },
    },
  ],
};

/**
 * Take every answer and Undo, and return what was sent. `gate` holds back the
 * response to an answer.
 */
function captureWrites(gate?: Promise<unknown>) {
  const sent: unknown[] = [];
  server.use(
    http.put(
      "*/api/v1/artists/:id/answers/:otherId",
      async ({ params, request }) => {
        sent.push([params.id, params.otherId, await request.json()]);
        await gate;
        return HttpResponse.json(REPLACED);
      },
    ),
    http.put("*/api/v1/artists/answers", async ({ request }) => {
      sent.push(await request.json());
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return sent;
}

const headings = () =>
  screen.queryAllByRole("heading").map((heading) => heading.textContent);

// Toasts outlive a test.
afterEach(() => {
  toast.dismiss();
});

describe("SameNameArtists", () => {
  it("shows nothing for an artist that shares its name with nobody", () => {
    renderSection({ includes: [], others: [] });

    expect(headings()).toEqual([]);
    expect(screen.queryByRole("list")).toBeNull();
  });

  it("says what each artist is, and links to the ones that stand alone", () => {
    renderSection({
      includes: [{ ...STRAY, id: "part", track_count: 0, example_title: null }],
      others: [
        { ...STRAY, track_count: 1204, disambiguation: "jazz trio from Leeds" },
      ],
    });

    expect(headings()).toEqual([
      "Includes 1 other artist",
      "Other artists named Meridian",
    ]);
    expect(screen.getByText("No tracks in your library")).toBeVisible();
    expect(
      screen.getByRole("button", {
        name: "Same artist",
        description: "jazz trio from Leeds · 1,204 tracks, including Slow Tide",
      }),
    ).toBeVisible();
    // The page of a part is this page, so it has no link.
    expect(
      screen.getAllByRole("link").map((link) => link.getAttribute("href")),
    ).toEqual(["/artists/stray"]);
  });

  it.each([
    ["includes", "musicbrainz", /MusicBrainz lists both under one artist/],
    ["includes", "user", /You said this is the same artist/],
    ["others", "musicbrainz", /MusicBrainz lists them as different artists/],
    ["others", "user", /You said this is a different artist/],
  ] as const)("says who decided: %s, %s", (list, decided_by, reason) => {
    renderSection({ [list]: [{ ...STRAY, decided_by }] });

    expect(screen.getByRole("button")).toHaveAccessibleDescription(reason);
  });

  it("asks for a difference only where nobody decided", () => {
    renderSection({
      others: [STRAY, { ...STRAY, id: "trio", decided_by: "musicbrainz" }],
    });

    expect(screen.getAllByRole("button", { name: "Same artist" })).toHaveLength(
      2,
    );
    expect(
      screen.getAllByRole("button", { name: "Different artists" }),
    ).toHaveLength(1);
  });

  it.each([
    ["Meridian (NO)", "Other artists"],
    ["MERIDIÁN", "Other artists named Meridian"],
  ])("does not say that %s has the name unless it does", (name, title) => {
    renderSection({ others: [{ ...STRAY, name, decided_by: "user" }] });

    expect(headings()).toEqual([title]);
  });

  it.each([
    ["Same artist", "others", true, "Meridian is now shown as one artist"],
    ["Different artists", "others", false, "Saved as different artists"],
    ["Separate", "includes", false, "Meridian is now shown on its own"],
  ] as const)(
    "%s: says so, and Undo sends back all that the answer replaced",
    async (button, list, same, message) => {
      const sent = captureWrites();
      renderSection({ [list]: [STRAY] });

      await userEvent.click(screen.getByRole("button", { name: button }));
      expect(await screen.findByText(message)).toBeInTheDocument();
      await userEvent.click(screen.getByRole("button", { name: "Undo" }));

      await waitFor(() =>
        expect(sent).toEqual([["duo", "stray", { same }], REPLACED]),
      );
    },
  );

  it("takes no second answer, in any row, until the first is saved", async () => {
    const saved = Promise.withResolvers<void>();
    captureWrites(saved.promise);
    renderSection({
      includes: [{ ...STRAY, id: "part", decided_by: "user" }],
      others: [STRAY],
    });

    await userEvent.click(screen.getByRole("button", { name: "Same artist" }));

    for (const name of ["Separate", "Different artists", "Same artist"]) {
      expect(screen.getByRole("button", { name })).toBeDisabled();
    }
    saved.resolve();
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Separate" })).toBeEnabled(),
    );
  });

  it("sends an Undo after the answer that was clicked before it", async () => {
    const saved = Promise.withResolvers<void>();
    const sent = captureWrites();
    renderSection({ others: [STRAY, { ...STRAY, id: "trio" }] });
    const [first, second] = screen.getAllByRole("button", {
      name: "Same artist",
    });
    await userEvent.click(first as HTMLElement);
    const undo = await screen.findByRole("button", { name: "Undo" });
    const later = captureWrites(saved.promise);

    await userEvent.click(second as HTMLElement);
    await userEvent.click(undo);
    await screen.findByText("Undoing…");

    expect(later).toEqual([["duo", "trio", { same: true }]]);
    saved.resolve();
    await waitFor(() =>
      expect(later).toEqual([["duo", "trio", { same: true }], REPLACED]),
    );
    expect(sent).toEqual([["duo", "stray", { same: true }]]);
  });

  it("says when an answer was not saved, and lets the user try again", async () => {
    server.use(
      http.put("*/api/v1/artists/:id/answers/:otherId", () =>
        HttpResponse.json(
          { error: { code: "NOT_FOUND", message: "Artist not found" } },
          { status: 404 },
        ),
      ),
    );
    renderSection({ others: [STRAY] });

    await userEvent.click(screen.getByRole("button", { name: "Same artist" }));

    expect(
      await screen.findByText("Failed to save your answer"),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Same artist" })).toBeEnabled(),
    );
  });
});
