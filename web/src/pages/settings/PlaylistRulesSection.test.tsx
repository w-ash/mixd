import { HttpResponse, http } from "msw";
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

/** The section over a server that keeps its rules. */
function setup(...rules: AssignmentSchema[]) {
  const deleted: string[] = [];
  const created: unknown[] = [];
  const runs: string[] = [];
  let kept = rules;
  server.use(
    http.get("*/api/v1/playlist-assignments", () =>
      HttpResponse.json({ data: kept }),
    ),
    http.delete("*/api/v1/playlist-assignments/:id", ({ params }) => {
      deleted.push(String(params.id));
      kept = kept.filter(({ id }) => id !== params.id);
      return new HttpResponse(null, { status: 204 });
    }),
    http.post("*/api/v1/playlist-assignments", async ({ request }) => {
      created.push(await request.json());
      return HttpResponse.json(
        { assignments: [], operation: { operation_id: "op-1", run_id: null } },
        { status: 202 },
      );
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
  return { deleted, created, runs };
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
    expect(star).toHaveTextContent("2 playlists · 1,210 songs");
    expect(within(star).getByText("Best of 2025")).toBeInTheDocument();
    expect(await block("Hmm")).toHaveTextContent("hasn't run yet");
    expect(await block("mood:chill")).toHaveTextContent(
      "Not in your account any more",
    );
    expect(
      screen
        .getAllByRole("region", { name: / rule$/ })
        .map((r) => r.getAttribute("aria-label")),
    ).toEqual(["Star rule", "Hmm rule", "mood:chill rule"]);
    expect(
      screen.getByText(/To empty a playlist and keep its ratings and tags/),
    ).toBeInTheDocument();
  });

  it("removes a rule from all of its playlists, and Undo makes it again", async () => {
    const { deleted, created } = setup(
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
    await waitFor(() =>
      expect(created).toEqual([
        {
          connector_playlist_ids: ["db-1", "db-2"],
          action_type: "set_preference",
          action_value: "star",
        },
      ]),
    );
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
