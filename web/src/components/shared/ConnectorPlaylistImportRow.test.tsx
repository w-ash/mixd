import { HttpResponse, http } from "msw";
import { toast } from "sonner";
import { afterEach, describe, expect, it, vi } from "vitest";

import type {
  ActiveAssignmentSchema,
  ConnectorPlaylistBrowseSchema,
} from "#/api/generated/model";
import { Toaster } from "#/components/ui/sonner";
import { makeConnectorPlaylistBrowse } from "#/test/factories";
import { server } from "#/test/setup";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
} from "#/test/test-utils";

import { ConnectorPlaylistImportRow } from "./ConnectorPlaylistImportRow";

const TAG_ASSIGN_ID = "aaaaaaaa-0000-0000-0000-000000000001";
const RATING_ASSIGN_ID = "aaaaaaaa-0000-0000-0000-000000000002";

const TAG: ActiveAssignmentSchema = {
  assignment_id: TAG_ASSIGN_ID,
  action_type: "add_tag",
  action_value: "mood:chill",
};

const RATING: ActiveAssignmentSchema = {
  assignment_id: RATING_ASSIGN_ID,
  action_type: "set_preference",
  action_value: "star",
};

const CHILL = makeConnectorPlaylistBrowse({
  connector_playlist_identifier: "sp1",
  name: "Chill Vibes",
  track_count: 247,
});

function setup(playlist: ConnectorPlaylistBrowseSchema = CHILL) {
  const onSelectedChange = vi.fn();
  const onAddRule = vi.fn();
  renderWithProviders(
    <ConnectorPlaylistImportRow
      playlist={playlist}
      connectorName="spotify"
      selected={false}
      onSelectedChange={onSelectedChange}
      onAddRule={onAddRule}
    />,
  );
  return { onSelectedChange, onAddRule };
}

const openMenu = () =>
  userEvent.click(
    screen.getByRole("button", { name: /More actions for Chill Vibes/ }),
  );

// Sonner keeps its toasts outside React, so they outlive a test.
afterEach(() => {
  toast.dismiss();
});

describe("ConnectorPlaylistImportRow", () => {
  it("renders the playlist, its meta line and what its rules give", () => {
    setup(
      makeConnectorPlaylistBrowse({ ...CHILL, current_assignments: [TAG] }),
    );

    expect(screen.getByText("Chill Vibes")).toBeInTheDocument();
    expect(screen.getByText("247")).toBeInTheDocument();
    expect(screen.getByText("mood:chill")).toBeInTheDocument();
    expect(screen.getByText("Not imported")).toBeInTheDocument();
  });

  it("reports checkbox toggles to the parent", async () => {
    const { onSelectedChange } = setup();

    await userEvent.click(screen.getByText("Chill Vibes"));

    expect(onSelectedChange).toHaveBeenCalledWith(true);
  });

  it("offers a new rule, and no remove without one", async () => {
    const { onAddRule } = setup();

    await openMenu();
    expect(screen.getAllByRole("menuitem").map((i) => i.textContent)).toEqual([
      "Add a rule…",
    ]);

    await userEvent.click(screen.getByRole("menuitem"));
    expect(onAddRule).toHaveBeenCalledWith(CHILL);
  });

  it("opens the playlist at the service, or says where it is", async () => {
    setup(
      makeConnectorPlaylistBrowse({
        ...CHILL,
        open_url: "https://open.example/playlist/1",
        open_hint: "In Your Library",
      }),
    );
    await openMenu();
    expect(
      screen.getByRole("menuitem", { name: "Open in Spotify" }),
    ).toHaveAttribute("href", "https://open.example/playlist/1");
    expect(screen.queryByText("In Your Library")).not.toBeInTheDocument();
  });

  it("says where a playlist without a link is", async () => {
    setup(
      makeConnectorPlaylistBrowse({ ...CHILL, open_hint: "In Your Library" }),
    );
    await openMenu();
    expect(screen.getByText("In Your Library")).toBeInTheDocument();
    expect(
      screen.queryByRole("menuitem", { name: /^Open in/ }),
    ).not.toBeInTheDocument();
  });

  it("offers to remove each rule", async () => {
    setup(
      makeConnectorPlaylistBrowse({
        ...CHILL,
        current_assignments: [TAG, RATING],
      }),
    );

    await openMenu();
    expect(screen.getAllByRole("menuitem").map((i) => i.textContent)).toEqual([
      "Add a rule…",
      "Remove rule: mood:chill",
      "Remove rule: Star",
    ]);
  });

  it("DELETEs the rule behind the Remove item", async () => {
    const deleteSpy = vi.fn(() => HttpResponse.json({}, { status: 204 }));
    server.use(
      http.delete(`*/api/v1/playlist-assignments/${TAG_ASSIGN_ID}`, deleteSpy),
    );
    setup(
      makeConnectorPlaylistBrowse({ ...CHILL, current_assignments: [TAG] }),
    );

    await openMenu();
    await userEvent.click(
      screen.getByRole("menuitem", { name: "Remove rule: mood:chill" }),
    );

    await waitFor(() => expect(deleteSpy).toHaveBeenCalledOnce());
  });

  it("Undo makes a removed rule again", async () => {
    const created: unknown[] = [];
    server.use(
      http.delete(
        `*/api/v1/playlist-assignments/${TAG_ASSIGN_ID}`,
        () => new HttpResponse(null, { status: 204 }),
      ),
      http.post("*/api/v1/playlist-assignments", async ({ request }) => {
        created.push(await request.json());
        return HttpResponse.json({}, { status: 202 });
      }),
    );
    renderWithProviders(<Toaster />);
    setup(
      makeConnectorPlaylistBrowse({
        ...CHILL,
        connector_playlist_db_id: "db-1",
        current_assignments: [TAG],
      }),
    );

    await openMenu();
    await userEvent.click(
      screen.getByRole("menuitem", { name: "Remove rule: mood:chill" }),
    );
    await userEvent.click(await screen.findByRole("button", { name: "Undo" }));

    await waitFor(() =>
      expect(created).toEqual([
        {
          connector_playlist_ids: ["db-1"],
          action_type: "add_tag",
          action_value: "mood:chill",
          only_songs_added_later: true,
        },
      ]),
    );
  });

  it("offers only a final remove for a playlist not in the account", async () => {
    const deleted: string[] = [];
    server.use(
      http.delete("*/api/v1/playlist-assignments/:id", ({ params }) => {
        deleted.push(String(params.id));
        return new HttpResponse(null, { status: 204 });
      }),
    );
    renderWithProviders(<Toaster />);
    setup(
      makeConnectorPlaylistBrowse({
        ...CHILL,
        accessible: false,
        current_assignments: [TAG],
      }),
    );

    await openMenu();
    expect(screen.getAllByRole("menuitem").map((i) => i.textContent)).toEqual([
      "Remove rule: mood:chill",
    ]);
    await userEvent.click(
      screen.getByRole("menuitem", { name: "Remove rule: mood:chill" }),
    );

    // The rule can't be made again, so the user confirms, and gets no Undo.
    expect(await screen.findByRole("dialog")).toHaveTextContent(
      "'Chill Vibes' is no longer in your account, so you can't make this rule again.",
    );
    expect(deleted).toEqual([]);
    await userEvent.click(screen.getByRole("button", { name: "Remove rule" }));
    expect(
      await screen.findByText("Removed the mood:chill rule from 'Chill Vibes'"),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Undo" }),
    ).not.toBeInTheDocument();
    expect(deleted).toEqual([TAG_ASSIGN_ID]);
  });
});
