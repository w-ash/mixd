import { delay, HttpResponse, http } from "msw";
import { toast } from "sonner";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ActiveAssignmentSchema, RuleSync } from "#/api/generated/model";
import { Toaster } from "#/components/ui/sonner";
import { makeConnectorMetadata } from "#/test/factories";
import { server } from "#/test/setup";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
  within,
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

/**
 * `sync`: what became of the run that applies the rule.
 * `replaces`: the rating rules that the server says a new one replaces.
 */
function setup(
  playlists: ReturnType<typeof playlist>[],
  {
    sync = "started",
    replaces = [],
    song_count = 0,
    changed_count = 0,
  }: {
    sync?: RuleSync;
    replaces?: [name: string, rating: string][];
    song_count?: number;
    changed_count?: number;
  } = {},
) {
  const created: unknown[] = [];
  const previewed: unknown[] = [];
  server.use(
    http.get("*/api/v1/tags", () => HttpResponse.json([])),
    http.post("*/api/v1/playlist-assignments/preview", async ({ request }) => {
      previewed.push(await request.json());
      return HttpResponse.json({
        replaces: replaces.map(([playlist_name, action_value], i) => ({
          connector_playlist_id: `p-${i}`,
          playlist_name,
          action_value,
        })),
        song_count,
      });
    }),
    http.post("*/api/v1/playlist-assignments", async ({ request }) => {
      created.push(await request.json());
      return HttpResponse.json(
        {
          assignments: [],
          operation: sync === "started" ? STARTED : null,
          sync,
          changed_count,
        },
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
  return { created, previewed, onOpenChange, onCreated };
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

  it("asks what happens to the songs that the old rule rated, before it saves", async () => {
    const { created } = setup([playlist("p-1", STAR)], {
      replaces: [["Playlist p-1", "star"]],
      song_count: 42,
      changed_count: 42,
    });
    expect(await screen.findByRole("button", { name: /^Star/ })).toBePressed();
    expect(add()).toHaveAttribute("aria-disabled", "true");

    await userEvent.click(screen.getByRole("button", { name: /^Yah/ }));
    const question = await screen.findByRole("group", {
      name: "42 songs still have the Star that it gave them. What happens to them?",
    });
    const [change, keep] = within(question).getAllByRole("radio");
    expect(change).toHaveAccessibleName("Change to Yah");
    expect(keep).toHaveAccessibleName("Keep as Star");
    expect(change).not.toBeChecked();
    expect(keep).not.toBeChecked();
    expect(add()).toHaveAccessibleDescription(
      "Choose what happens to the 42 songs first.",
    );
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("Songs that you rated yourself stay");
    expect(dialog).toHaveTextContent("takes no like back");

    await userEvent.click(change);
    await userEvent.click(add());

    await waitFor(() =>
      expect(created).toEqual([
        {
          connector_playlist_ids: ["p-1"],
          action_type: "set_preference",
          action_value: "yah",
          replaced_ratings: "change",
        },
      ]),
    );
    expect(
      await screen.findByText(/^Changed 42 songs to Yah\./),
    ).toBeInTheDocument();
  });

  it("doesn't say that the songs get it now before it knows", async () => {
    setup([playlist("p-1", STAR)], {
      replaces: [["Playlist p-1", "star"]],
    });
    const now = /get it now/;
    await screen.findByRole("button", { name: /^Star/ });
    expect(screen.queryByText(now)).not.toBeInTheDocument();
    server.use(
      http.post(
        "*/api/v1/playlist-assignments/preview",
        () => delay("infinite"),
        {
          once: true,
        },
      ),
    );

    await userEvent.click(screen.getByRole("button", { name: /^Yah/ }));
    expect(add()).toHaveAccessibleDescription(
      "Checking which rule this one replaces…",
    );
    expect(screen.queryByText(now)).not.toBeInTheDocument();
    expect(
      screen.getByText(/^Each song that you add on Spotify gets it\./),
    ).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /^Hmm/ }));
    expect(
      await screen.findByText(/from now on gets it\./),
    ).toBeInTheDocument();
  });

  it("asks again when the user picks another rating, and can keep the old ratings", async () => {
    const { created } = setup([playlist("p-1"), playlist("p-2")], {
      replaces: [
        ["Playlist p-1", "hmm"],
        ["Playlist p-2", "yah"],
      ],
      song_count: 1,
    });
    await userEvent.click(await screen.findByRole("button", { name: /^Skip/ }));
    await userEvent.click(
      await screen.findByRole("radio", { name: "Change to Skip" }),
    );

    await userEvent.click(screen.getByRole("button", { name: /^Star/ }));
    const keep = await screen.findByRole("radio", { name: "Keep as it is" });
    expect(
      screen.getByRole("radio", { name: "Change to Star" }),
    ).not.toBeChecked();
    expect(screen.getByRole("dialog")).toHaveTextContent(
      "2 playlists have another rating rule. This one takes its place.",
    );
    // A better rating can't cost a like.
    expect(screen.getByRole("dialog")).not.toHaveTextContent("like back");

    await userEvent.click(keep);
    await userEvent.click(add());
    await waitFor(() =>
      expect(created).toEqual([
        expect.objectContaining({
          action_value: "star",
          replaced_ratings: "keep",
        }),
      ]),
    );
  });

  it("asks nothing when no rule is replaced", async () => {
    const { created } = setup([playlist("p-1")]);
    await userEvent.click(await screen.findByRole("button", { name: /^Yah/ }));
    await waitFor(() => expect(add()).not.toHaveAttribute("aria-disabled"));
    expect(screen.queryByText(/takes its place/)).not.toBeInTheDocument();

    await userEvent.click(add());
    await waitFor(() =>
      expect(created).toEqual([
        {
          connector_playlist_ids: ["p-1"],
          action_type: "set_preference",
          action_value: "yah",
        },
      ]),
    );
  });

  it.each([
    [["p-1"], "Each song that you add on Spotify from now on gets it."],
    [
      ["p-1", "p-2"],
      "The songs in the other playlist get it now, and so does each song that you add on Spotify later.",
    ],
    [
      ["p-1", "p-2", "p-3"],
      "The songs in the other 2 playlists get it now, and so does each song that you add on Spotify later.",
    ],
  ])(
    "says which songs get the rating now when the rule replaces one of %j",
    async (ids, sentence) => {
      setup(
        ids.map((id) => playlist(id)),
        { replaces: [["Playlist p-1", "star"]], song_count: 2 },
      );

      await userEvent.click(
        await screen.findByRole("button", { name: /^Yah/ }),
      );

      expect(
        await screen.findByText(sentence, { exact: false }),
      ).toBeInTheDocument();
    },
  );

  it("replaces a rule without a question when no song has its rating", async () => {
    const { created, previewed } = setup([playlist("p-1", STAR)], {
      replaces: [["Playlist p-1", "star"]],
    });
    await userEvent.click(await screen.findByRole("button", { name: /^Yah/ }));
    expect(await screen.findByText(/takes its place/)).toBeInTheDocument();
    expect(
      screen.queryByRole("radio", { name: /^Keep/ }),
    ).not.toBeInTheDocument();

    await userEvent.click(add());
    await waitFor(() =>
      expect(created).toEqual([
        {
          connector_playlist_ids: ["p-1"],
          action_type: "set_preference",
          action_value: "yah",
        },
      ]),
    );
    // The saved rule leaves nothing to ask the server about.
    expect(await screen.findByText("Rule added")).toBeInTheDocument();
    expect(previewed).toHaveLength(1);
  });

  it("adds no rating rule while it can't tell what the rule replaces", async () => {
    const { created } = setup([playlist("p-1")]);
    server.use(
      http.post(
        "*/api/v1/playlist-assignments/preview",
        () =>
          HttpResponse.json(
            { error: { code: "BAD_REQUEST", message: "No" } },
            { status: 400 },
          ),
        { once: true },
      ),
    );
    await userEvent.click(await screen.findByRole("button", { name: /^Yah/ }));
    const again = await screen.findByRole("button", { name: "Try again" });
    await userEvent.click(add());
    expect(created).toEqual([]);

    await userEvent.click(again);
    await waitFor(() => expect(add()).not.toHaveAttribute("aria-disabled"));
  });

  it.each([
    [
      "running",
      "Your rules are running already. The next run rates these songs.",
    ],
    [
      "not_started",
      "The run couldn't start. Press Run now in Settings → Sync to rate these songs.",
    ],
  ] as const)(
    "says what rates the songs when the sync is %s",
    async (sync, sentence) => {
      const { onCreated, onOpenChange } = setup([playlist("p-1")], { sync });

      await userEvent.click(
        await screen.findByRole("button", { name: /^Yah/ }),
      );
      await waitFor(() => expect(add()).not.toHaveAttribute("aria-disabled"));
      await userEvent.click(add());

      expect(await screen.findByText("Rule added")).toBeInTheDocument();
      expect(screen.getByText(sentence)).toBeInTheDocument();
      expect(onOpenChange).toHaveBeenCalledWith(false);
      expect(onCreated).toHaveBeenCalledWith(null);
    },
  );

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

  it.each([
    [
      "Star",
      "A song you add becomes a Star, unless you rated it Nah or Skip since.",
    ],
    [
      "Yah",
      "A song you add becomes a Yah, unless you rated it Nah or Skip since. A Star stays a Star.",
    ],
    ["Hmm", "A song you add becomes a Hmm, unless it has a rating already."],
    ["Nah", "A song you add becomes a Nah, unless it has a better rating."],
  ])("says what a %s rule does, in one sentence", async (name, sentence) => {
    setup([playlist("p-1")]);
    await userEvent.click(
      await screen.findByRole("button", { name: new RegExp(`^${name}`) }),
    );
    expect(screen.getByText(sentence)).toBeInTheDocument();
  });
});
