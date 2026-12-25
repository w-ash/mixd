import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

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

/** Take every answer, and return what was sent. */
function captureAnswers() {
  const sent: string[] = [];
  const path = "*/api/v1/artists/:id/answers/:otherId";
  server.use(
    http.put(path, async ({ params, request }) => {
      const { same } = (await request.json()) as { same: boolean };
      sent.push(`${params.id}/${params.otherId} same: ${same}`);
      return new HttpResponse(null, { status: 204 });
    }),
    http.delete(path, ({ params }) => {
      sent.push(`${params.id}/${params.otherId} forget`);
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return sent;
}

const headings = () =>
  screen.queryAllByRole("heading").map((heading) => heading.textContent);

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
    ["includes", "musicbrainz", /MusicBrainz lists both Spotify pages/],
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
    ["Same artist", "others", null, "same: true", "forget"],
    ["Same artist", "others", "musicbrainz", "same: true", "forget"],
    ["Same artist", "others", "user", "same: true", "same: false"],
    ["Different artists", "others", null, "same: false", "forget"],
    ["Separate", "includes", "musicbrainz", "same: false", "forget"],
    ["Separate", "includes", "user", "same: false", "same: true"],
  ] as const)(
    "%s in %s, decided by %s: Undo restores what the user had said",
    async (button, list, decided_by, answer, undone) => {
      const sent = captureAnswers();
      renderSection({ [list]: [{ ...STRAY, decided_by }] });

      await userEvent.click(screen.getByRole("button", { name: button }));
      await userEvent.click(
        await screen.findByRole("button", { name: "Undo" }),
      );

      await waitFor(() =>
        expect(sent).toEqual([`duo/stray ${answer}`, `duo/stray ${undone}`]),
      );
    },
  );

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
