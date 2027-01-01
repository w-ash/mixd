import { delay, HttpResponse, http } from "msw";
import { toast } from "sonner";
import { afterEach, describe, expect, it } from "vitest";

import type { AssignmentSchema } from "#/api/generated/model";
import { Toaster } from "#/components/ui/sonner";
import {
  makeConnectorMetadata,
  makeConnectorPlaylistBrowse,
  makeSyncTarget,
} from "#/test/factories";
import { server } from "#/test/setup";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
  within,
} from "#/test/test-utils";

import { PlaylistRulesSection } from "./PlaylistRulesSection";

const TARGET = makeSyncTarget({
  id: "spotify:playlist_rules",
  label: "Spotify playlist rules",
  service: "spotify",
  kind: "playlist_rules",
});

const rule = (
  id: string,
  playlist_name: string,
  overrides: Partial<AssignmentSchema> = {},
): AssignmentSchema => ({
  id,
  connector_name: "spotify",
  connector_playlist_id: `db-${id}`,
  playlist_name,
  action_type: "set_preference",
  action_value: "star",
  song_count: 10,
  last_run_at: "2026-12-01T10:00:00Z",
  accessible: true,
  ...overrides,
});

const TAG = { action_type: "add_tag", action_value: "mood:chill" } as const;

/** The section over a server that keeps its rules, and refuses what the test says. */
function setup(...rules: AssignmentSchema[]) {
  const failing = new Map<string, number>();
  const deleted: string[] = [];
  const restored: string[] = [];
  const conflicts = new Set<string>();
  const down = new Set<string>();
  const runs: string[] = [];
  let kept = rules;
  server.use(
    http.get("*/api/v1/playlist-assignments", () =>
      HttpResponse.json({ data: kept }),
    ),
    http.delete("*/api/v1/playlist-assignments/:id", async ({ params }) => {
      const status = failing.get(String(params.id));
      if (status) {
        return HttpResponse.json(
          { error: { code: "CONFLICT", message: "Try again later" } },
          { status },
        );
      }
      // Slower than a failure, as when the list is read again too early.
      await delay(50);
      deleted.push(String(params.id));
      kept = kept.filter(({ id }) => id !== params.id);
      return new HttpResponse(null, { status: 204 });
    }),
    http.post("*/api/v1/playlist-assignments/:id/restore", ({ params }) => {
      const id = String(params.id);
      if (conflicts.has(id)) {
        return HttpResponse.json(
          { error: { code: "CONFLICT", message: "It has another rule" } },
          { status: 409 },
        );
      }
      if (down.has(id)) {
        return HttpResponse.json(
          { error: { code: "INTERNAL_ERROR", message: "Something broke" } },
          { status: 500 },
        );
      }
      restored.push(id);
      const back = rules.find((r) => r.id === id) as AssignmentSchema;
      kept = [...kept, back];
      return HttpResponse.json(back);
    }),
    http.post("*/api/v1/sync/targets/:target/run", ({ params }) => {
      runs.push(decodeURIComponent(String(params.target)));
      return HttpResponse.json({ operation_id: "op-2", run_id: null });
    }),
    http.get("*/api/v1/connectors", () =>
      HttpResponse.json([
        makeConnectorMetadata({ name: "spotify", status: "connected" }),
      ]),
    ),
    http.get("*/api/v1/connectors/spotify/playlists", () =>
      HttpResponse.json({
        data: [makeConnectorPlaylistBrowse({ name: "Road Trip" })],
        from_cache: true,
        fetched_at: null,
      }),
    ),
  );
  renderWithProviders(
    <>
      <PlaylistRulesSection targets={[TARGET]} checkpoints={[]} />
      <Toaster />
    </>,
  );
  return { deleted, restored, conflicts, down, runs, failing };
}

const block = (name: string) =>
  screen.findByRole("region", { name: `${name} rule` });

// Sonner keeps its toasts outside React, so they outlive a test.
afterEach(() => {
  toast.dismiss();
});

describe("PlaylistRulesSection", () => {
  it("groups the playlists by what they give, ratings from best to worst first", async () => {
    setup(
      rule("1", "Chill", TAG),
      rule("2", "To Hear", { action_value: "hmm", last_run_at: null }),
      rule("3", "Best"),
      rule("4", "Best of 2025", { song_count: 1_200 }),
      rule("5", "Gone", { accessible: false, ...TAG }),
    );

    const star = await block("Star");
    expect(star).toHaveTextContent("2 playlists · 1,210 songs so far");
    expect(within(star).getByText("Best of 2025")).toBeInTheDocument();
    expect(star).toHaveTextContent("1,200 songs so far · ran");
    expect(await block("Hmm")).toHaveTextContent("hasn't run yet");
    expect(await block("mood:chill")).toHaveTextContent(
      "Not in your account any more",
    );
    expect(
      screen
        .getAllByRole("region", { name: / rule$/ })
        .map((r) => r.getAttribute("aria-label")),
    ).toEqual(["Star rule", "Hmm rule", "mood:chill rule"]);
    expect(star).toHaveTextContent(
      "A song you add becomes a Star, unless you rated it Nah or Skip since.",
    );
    expect(
      screen.getByText(
        "A song that you take out of a playlist keeps its rating and tags.",
      ),
    ).toBeInTheDocument();
  });

  it("removes a rule from all of its playlists, and Undo brings it back", async () => {
    const { deleted, restored } = setup(
      rule("1", "Best"),
      rule("2", "Best of 2025"),
      rule("3", "Chill", TAG),
    );

    await userEvent.click(
      within(await block("Star")).getByRole("button", {
        name: "Remove the Star rule",
      }),
    );

    expect(
      await screen.findByText("Removed the Star rule from 2 playlists"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("The songs keep their rating."),
    ).toBeInTheDocument();
    expect(deleted.toSorted()).toEqual(["1", "2"]);
    expect(
      screen.queryByRole("region", { name: "Star rule" }),
    ).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(await block("Star")).toHaveTextContent("2 playlists · 20 songs");
    expect(restored.toSorted()).toEqual(["1", "2"]);
  });

  it("says which playlist kept its rule, and undoes the ones that lost it", async () => {
    const { restored, failing } = setup(
      rule("1", "Best"),
      rule("2", "Best of 2025"),
      rule("3", "Best of 2024"),
    );
    failing.set("2", 409);

    await userEvent.click(
      await screen.findByRole("button", { name: "Remove the Star rule" }),
    );

    expect(
      await screen.findByText("Removed the Star rule from 2 playlists"),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/^Couldn't remove it from 'Best of 2025'\./),
    ).toBeInTheDocument();
    expect(await block("Star")).toHaveTextContent("1 playlist ·");

    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    await waitFor(() => expect(restored.toSorted()).toEqual(["1", "3"]));
  });

  it("counts a rule that is gone already as removed", async () => {
    const { failing } = setup(rule("1", "Best"), rule("2", "Best of 2025"));
    failing.set("2", 404);

    await userEvent.click(
      await screen.findByRole("button", { name: "Remove the Star rule" }),
    );

    expect(
      await screen.findByText("Removed the Star rule from 2 playlists"),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Couldn't remove it/)).not.toBeInTheDocument();
  });

  it("offers no Undo when nothing was removed", async () => {
    const { failing } = setup(rule("1", "Best"));
    failing.set("1", 409);

    await userEvent.click(
      await screen.findByRole("button", { name: "Remove the Star rule" }),
    );

    expect(
      await screen.findByText("Couldn't remove the rule"),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Undo" }),
    ).not.toBeInTheDocument();
  });

  it("brings back a rule for a playlist that is no longer in the account", async () => {
    const { deleted, restored } = setup(
      rule("1", "Gone", { accessible: false }),
    );

    await userEvent.click(
      await screen.findByRole("button", { name: "Remove the Star rule" }),
    );
    await userEvent.click(await screen.findByRole("button", { name: "Undo" }));

    expect(await block("Star")).toHaveTextContent("Gone");
    expect(deleted).toEqual(["1"]);
    expect(restored).toEqual(["1"]);
  });

  it("names the playlist that has another rating rule since, and brings back the others", async () => {
    const { conflicts } = setup(rule("1", "Best"), rule("2", "Best of 2025"));
    conflicts.add("2");

    await userEvent.click(
      await screen.findByRole("button", { name: "Remove the Star rule" }),
    );
    await userEvent.click(await screen.findByRole("button", { name: "Undo" }));

    expect(
      await screen.findByText(
        "'Best of 2025' has another rating rule now. The rule is back on 'Best'.",
      ),
    ).toBeInTheDocument();
    expect(await block("Star")).toHaveTextContent("1 playlist ·");
    expect(
      screen.queryByRole("button", { name: "Try again" }),
    ).not.toBeInTheDocument();
  });

  it("names every playlist with another rating rule, when none comes back", async () => {
    const { conflicts } = setup(rule("1", "Best"), rule("2", "Best of 2025"));
    conflicts.add("1").add("2");

    await userEvent.click(
      await screen.findByRole("button", { name: "Remove the Star rule" }),
    );
    await userEvent.click(await screen.findByRole("button", { name: "Undo" }));

    expect(
      await screen.findByText(
        "'Best', 'Best of 2025' have another rating rule now.",
      ),
    ).toBeInTheDocument();
  });

  it("offers a second try when Undo fails for a reason that can pass", async () => {
    const { conflicts, down, restored } = setup(
      rule("1", "Best"),
      rule("2", "Best of 2025"),
    );
    conflicts.add("1");
    down.add("2");

    await userEvent.click(
      await screen.findByRole("button", { name: "Remove the Star rule" }),
    );
    await userEvent.click(await screen.findByRole("button", { name: "Undo" }));
    const again = await screen.findByRole("button", { name: "Try again" });
    conflicts.clear();
    down.clear();
    await userEvent.click(again);

    await waitFor(() => expect(restored.toSorted()).toEqual(["1", "2"]));
  });

  it("says that the songs keep their tag", async () => {
    setup(rule("1", "Chill", TAG));

    await userEvent.click(
      await screen.findByRole("button", { name: "Remove the mood:chill rule" }),
    );

    expect(
      await screen.findByText("Removed the mood:chill rule from 'Chill'"),
    ).toBeInTheDocument();
    expect(screen.getByText("The songs keep their tag.")).toBeInTheDocument();
  });

  it("says once, on the rule, that the service gives no songs for its playlist", async () => {
    setup(
      rule("1", "Best"),
      rule("2", "Old", { unreadable_since: "2026-12-03T12:00:00Z" }),
    );

    const star = await block("Star");
    expect(
      within(star).getByText(
        "No songs from Spotify since Dec 3, 2026. The playlist is deleted or empty.",
      ),
    ).toBeInTheDocument();
    expect(within(star).getAllByText(/ran /)).toHaveLength(1);
  });

  it("removes one playlist from a rule", async () => {
    const { deleted } = setup(rule("1", "Best"), rule("2", "Best of 2025"));

    await userEvent.click(
      within(await block("Star")).getByRole("button", {
        name: "Remove Best of 2025 from the Star rule",
      }),
    );

    await waitFor(() => expect(deleted).toEqual(["2"]));
  });

  it("shows the first playlists of a long rule, and the rest on demand", async () => {
    setup(
      ...["a", "b", "c", "d", "e", "f"].map((id) => rule(id, `List ${id}`)),
    );

    const star = await block("Star");
    expect(within(star).getAllByRole("listitem")).toHaveLength(4);
    await userEvent.click(
      within(star).getByRole("button", { name: "Show all 6 playlists" }),
    );
    expect(within(star).getAllByRole("listitem")).toHaveLength(6);
  });

  it("runs the rules of the service now", async () => {
    const { runs } = setup(rule("1", "Best"));

    await userEvent.click(
      await screen.findByRole("button", { name: "Run now" }),
    );

    await waitFor(() => expect(runs).toEqual(["spotify:playlist_rules"]));
  });

  it("leads from no rules to the playlists of the service", async () => {
    setup();

    await screen.findByText("No playlist rules yet");
    await userEvent.click(
      await screen.findByRole("button", { name: "Add a rule" }),
    );

    expect(
      await screen.findByRole("heading", {
        name: "Choose playlists on Spotify",
      }),
    ).toBeInTheDocument();
    expect(await screen.findByText("Road Trip")).toBeInTheDocument();
  });
});
