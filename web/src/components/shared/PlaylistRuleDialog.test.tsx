import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";

import type { ActiveAssignmentSchema } from "#/api/generated/model";
import { makeConnectorMetadata } from "#/test/factories";
import { server } from "#/test/setup";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
} from "#/test/test-utils";

import { PlaylistRuleDialog } from "./PlaylistRuleDialog";

const STAR: ActiveAssignmentSchema = {
  assignment_id: "a-1",
  action_type: "set_preference",
  action_value: "star",
};

const playlist = (
  id: string,
  ...current_assignments: ActiveAssignmentSchema[]
) => ({
  connector_playlist_db_id: id,
  name: `Playlist ${id}`,
  current_assignments,
});

function setup(...playlists: ReturnType<typeof playlist>[]) {
  const created: unknown[] = [];
  server.use(
    http.get("*/api/v1/tags", () => HttpResponse.json([])),
    http.post("*/api/v1/playlist-assignments", async ({ request }) => {
      created.push(await request.json());
      return HttpResponse.json(
        { assignments: [], operation: { operation_id: "op-1", run_id: null } },
        { status: 202 },
      );
    }),
  );
  const onOpenChange = vi.fn();
  renderWithProviders(
    <PlaylistRuleDialog
      open
      onOpenChange={onOpenChange}
      connector={makeConnectorMetadata({ name: "spotify" })}
      playlists={playlists}
    />,
  );
  return { created, onOpenChange };
}

const add = () => screen.getByRole("button", { name: "Add rule" });

describe("PlaylistRuleDialog", () => {
  it("gives the songs a tag", async () => {
    const { created, onOpenChange } = setup(playlist("p-1"));

    await userEvent.click(await screen.findByRole("radio", { name: "A tag" }));
    expect(add()).toBeDisabled();
    await userEvent.type(
      screen.getByPlaceholderText(/Type a tag/),
      "mood:chill{Enter}",
    );
    await userEvent.click(add());

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(created).toEqual([
      {
        connector_playlist_ids: ["p-1"],
        action_type: "add_tag",
        action_value: "mood:chill",
      },
    ]);
  });

  it("starts from the rating that the playlist gives, and says that a new one replaces it", async () => {
    setup(playlist("p-1", STAR));

    expect(await screen.findByRole("button", { name: /^Star/ })).toBePressed();
    expect(add()).toBeDisabled();

    await userEvent.click(screen.getByRole("button", { name: /^Yah/ }));
    expect(
      screen.getByText(/takes the place of the rating rule/),
    ).toBeInTheDocument();
    expect(add()).toBeEnabled();
  });

  it("counts the playlists whose rating rule it replaces", async () => {
    setup(playlist("p-1", STAR), playlist("p-2"), playlist("p-3", STAR));

    await userEvent.click(await screen.findByRole("button", { name: /^Yah/ }));
    expect(
      screen.getByText(/^2 playlists already have another rating rule/),
    ).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /^Star/ }));
    expect(screen.queryByText(/another rating rule/)).not.toBeInTheDocument();
    expect(add()).toBeEnabled();
  });
});
