import { HttpResponse, http } from "msw";
import { toast } from "sonner";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ActiveAssignmentSchema } from "#/api/generated/model";
import { Toaster } from "#/components/ui/sonner";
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

const STARTED = { operation_id: "op-1", run_id: null };

/** `running`: a sync of the rules runs already, so the server starts none. */
function setup(
  playlists: ReturnType<typeof playlist>[],
  { running = false } = {},
) {
  const created: unknown[] = [];
  server.use(
    http.get("*/api/v1/tags", () => HttpResponse.json([])),
    http.post("*/api/v1/playlist-assignments", async ({ request }) => {
      created.push(await request.json());
      return HttpResponse.json(
        { assignments: [], operation: running ? null : STARTED },
        { status: 202 },
      );
    }),
  );
  const onOpenChange = vi.fn();
  const onCreated = vi.fn();
  renderWithProviders(
    <>
      <PlaylistRuleDialog
        open
        onOpenChange={onOpenChange}
        connector={makeConnectorMetadata({ name: "spotify" })}
        playlists={playlists}
        onCreated={onCreated}
      />
      <Toaster />
    </>,
  );
  return { created, onOpenChange, onCreated };
}

const add = () => screen.getByRole("button", { name: "Add rule" });

// Sonner keeps its toasts outside React, so they outlive a test.
afterEach(() => {
  toast.dismiss();
});

describe("PlaylistRuleDialog", () => {
  it("gives the songs a tag", async () => {
    const { created, onOpenChange } = setup([playlist("p-1")]);

    await userEvent.click(await screen.findByRole("radio", { name: "A tag" }));
    expect(add()).toHaveAttribute("aria-disabled", "true");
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
    setup([playlist("p-1", STAR)]);

    expect(await screen.findByRole("button", { name: /^Star/ })).toBePressed();
    expect(add()).toHaveAttribute("aria-disabled", "true");

    await userEvent.click(screen.getByRole("button", { name: /^Yah/ }));
    expect(
      screen.getByText(/takes the place of the rating rule/),
    ).toBeInTheDocument();
    expect(add()).not.toHaveAttribute("aria-disabled");
  });

  it("counts the playlists whose rating rule it replaces", async () => {
    setup([playlist("p-1", STAR), playlist("p-2"), playlist("p-3", STAR)]);

    await userEvent.click(await screen.findByRole("button", { name: /^Yah/ }));
    expect(
      screen.getByText(/^2 playlists already have another rating rule/),
    ).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /^Star/ }));
    expect(screen.queryByText(/another rating rule/)).not.toBeInTheDocument();
    expect(add()).not.toHaveAttribute("aria-disabled");
  });

  it("says that the next run applies a rule that is saved while a sync runs", async () => {
    const { onCreated, onOpenChange } = setup([playlist("p-1")], {
      running: true,
    });

    await userEvent.click(await screen.findByRole("button", { name: /^Yah/ }));
    await userEvent.click(add());

    expect(await screen.findByText("Rule added")).toBeInTheDocument();
    expect(
      screen.getByText(
        "Your rules are running already. The next run rates these songs.",
      ),
    ).toBeInTheDocument();
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(onCreated).toHaveBeenCalledWith(null);
  });

  it("says why it can't add a rule", async () => {
    const { created } = setup([playlist("p-1", STAR)]);

    await screen.findByRole("button", { name: /^Star/ });
    expect(add()).toHaveAccessibleDescription(
      "The playlist already has this rule.",
    );
    await userEvent.click(add());
    expect(created).toEqual([]);

    await userEvent.click(screen.getByRole("radio", { name: "A tag" }));
    expect(add()).toHaveAccessibleDescription("Choose a tag first.");
  });

  it("says what happens to the ratings that the songs have, and when one leaves", async () => {
    setup([playlist("p-1")]);

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("never lowers a rating");
    expect(dialog).toHaveTextContent(
      "falls back to the rating of another rule, to the one you gave it before, or to Yah if you like it on a service",
    );

    await userEvent.click(screen.getByRole("radio", { name: "A tag" }));
    expect(dialog).not.toHaveTextContent("never lowers a rating");
    expect(dialog).toHaveTextContent(
      "loses the tag, unless another rule gives it",
    );
  });
});
