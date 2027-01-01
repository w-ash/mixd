import { HttpResponse, http } from "msw";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type {
  CheckpointStatusSchema,
  SyncTargetSchema,
} from "#/api/generated/model";
import type { OperationProgress } from "#/hooks/useOperationProgress";
import { __resetRunToastLedger } from "#/lib/operation-toast-ledger";
import { makeSyncTarget } from "#/test/factories";
import { server } from "#/test/setup";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
  within,
} from "#/test/test-utils";

import { Sync } from "./Sync";

// Drive the SSE stream deterministically: the terminal event is what fires the
// completion toast, and there is no live stream in jsdom. Operation ids are
// recorded so tests can assert which id a card attached its stream to.
let mockProgress: OperationProgress | null = null;
let mockIsActive = false;
const seenOperationIds: (string | null)[] = [];
vi.mock("#/hooks/useOperationProgress", async () => {
  const actual = await vi.importActual<
    typeof import("#/hooks/useOperationProgress")
  >("#/hooks/useOperationProgress");
  return {
    ...actual,
    // Progress only exists once a card has started something, as in prod: a
    // card with no operation is not looking at anyone else's run.
    useOperationProgress: (operationId: string | null) => {
      seenOperationIds.push(operationId);
      return {
        progress: operationId ? mockProgress : null,
        isActive: operationId ? mockIsActive : false,
      };
    },
  };
});

const mockRunCompleted = vi.fn();
vi.mock("#/lib/toasts", async () => {
  const actual =
    await vi.importActual<typeof import("#/lib/toasts")>("#/lib/toasts");
  return {
    ...actual,
    toasts: {
      ...actual.toasts,
      runCompleted: (...a: unknown[]) => mockRunCompleted(...a),
    },
  };
});

beforeEach(() => {
  mockProgress = null;
  mockIsActive = false;
  seenOperationIds.length = 0;
  mockRunCompleted.mockReset();
  __resetRunToastLedger();
});

const checkpoints: CheckpointStatusSchema[] = [
  {
    target: "spotify:likes",
    has_previous_sync: true,
    last_sync_timestamp: "2025-12-01T10:00:00Z",
    local_count: 40,
    remote_total: 100,
  },
  {
    target: "lastfm:plays",
    has_previous_sync: false,
    last_sync_timestamp: null,
  },
  {
    target: "apple:plays",
    has_previous_sync: true,
    last_sync_timestamp: "2025-12-02T10:00:00Z",
    last_polled_at: "2025-12-02T10:00:00Z",
    poll_health: "healthy",
    possible_gap: true,
  },
  {
    target: "lastfm:likes_export",
    has_previous_sync: false,
    last_sync_timestamp: null,
    unsent_count: 1250,
    to_take_back_count: 0,
  },
  {
    target: "apple:likes_export",
    has_previous_sync: false,
    last_sync_timestamp: null,
    unsent_count: 11570,
    to_take_back_count: 0,
  },
];

const LASTFM_PLAYS = makeSyncTarget({
  modes: ["incremental", "full"],
});
const SPOTIFY_PLAYS = makeSyncTarget({
  id: "spotify:plays",
  label: "Spotify plays",
  service: "spotify",
  note: "Spotify keeps only your 50 latest plays.",
  self_managed: true,
});
const SPOTIFY_LIKES = makeSyncTarget({
  id: "spotify:likes",
  label: "Spotify likes",
  service: "spotify",
  kind: "likes",
});
const SPOTIFY_EXPORT = makeSyncTarget({
  id: "spotify:likes_export",
  label: "Likes to Spotify",
  service: "spotify",
  kind: "likes_export",
});
const LIKES_EXPORT = makeSyncTarget({
  id: "lastfm:likes_export",
  label: "Likes to Last.fm",
  kind: "likes_export",
});

const HEARTS_EXPORT = makeSyncTarget({
  id: "apple:likes_export",
  label: "Likes to Apple Music",
  service: "apple",
  kind: "likes_export",
  note: "Apple Music also adds each song to your library.",
});

/** The page with these syncs. Returns the body of each run that it starts. */
function renderSync(...targets: SyncTargetSchema[]) {
  const started: { target: string; body: unknown }[] = [];
  server.use(
    http.get("*/api/v1/imports/checkpoints", () =>
      HttpResponse.json(checkpoints),
    ),
    http.get("*/api/v1/sync/targets", () =>
      HttpResponse.json({ data: targets }),
    ),
    http.get("*/api/v1/connectors/spotify/play-polling", () =>
      HttpResponse.json({
        service: "spotify",
        enabled: true,
        interval_minutes: 30,
      }),
    ),
    http.post(
      "*/api/v1/sync/targets/:target/run",
      async ({ request, params }) => {
        started.push({
          target: decodeURIComponent(String(params.target)),
          body: await request.json(),
        });
        return HttpResponse.json({ operation_id: "op-1", run_id: "run-1" });
      },
    ),
  );
  renderWithProviders(<Sync />);
  return started;
}

/** What waits for an export of likes: how many to send, and to take back. */
const waiting = (
  target: SyncTargetSchema,
  unsent_count: number | null,
  to_take_back_count: number | null = 0,
) =>
  http.get("*/api/v1/imports/checkpoints", () =>
    HttpResponse.json([
      {
        target: target.id,
        has_previous_sync: true,
        last_sync_timestamp: null,
        unsent_count,
        to_take_back_count,
      },
    ]),
  );

/** The card of a sync. A sync of likes is a named part of its service's card. */
async function findCard(title: string) {
  return (await screen.findByText(title)).closest(
    "section[aria-labelledby], div.rounded-xl",
  ) as HTMLElement;
}

/** Opens the form for a first schedule. */
const openSchedule = async (card: HTMLElement) =>
  userEvent.click(
    await within(card).findByRole("button", { name: "Set a schedule" }),
  );

/** Keeps the setting of what a like means. Returns each saved change. */
function keepLikeMeans(like_means: Record<string, string>) {
  const saved: unknown[] = [];
  server.use(
    http.get("*/api/v1/settings", () =>
      HttpResponse.json({ theme_mode: "dark", like_means }),
    ),
    http.patch("*/api/v1/settings", async ({ request }) => {
      const body = (await request.json()) as { like_means: object };
      saved.push(body);
      Object.assign(like_means, body.like_means);
      return HttpResponse.json({ theme_mode: "dark", like_means });
    }),
  );
  return saved;
}

describe("sync cards", () => {
  it("gives every sync that the server lists a card, a schedule and a button", async () => {
    // A service that this build has never heard of.
    renderSync(
      makeSyncTarget({
        // @ts-expect-error -- not in this build's list of targets
        id: "newfm:likes",
        label: "New FM likes",
        service: "newfm",
        kind: "likes",
      }),
    );

    const card = await findCard("Likes from newfm");
    expect(
      await within(card).findByRole("button", { name: "Set a schedule" }),
    ).toBeInTheDocument();
    expect(within(card).getByRole("button", { name: "Import" })).toBeEnabled();
  });

  it("gives a self-managed sync the read-only cadence, not the picker", async () => {
    // The server owns this split: one schedule row per (user, target), and a
    // self-managed target's interval is rewritten by the poller — the picker
    // would overwrite it and switch the backoff off.
    renderSync(SPOTIFY_PLAYS);

    expect(await screen.findByText("Every 30 minutes")).toBeInTheDocument();
    expect(screen.getByLabelText("Automatic play polling")).toBeInTheDocument();
    expect(screen.getByText(SPOTIFY_PLAYS.note as string)).toBeInTheDocument();
  });

  it("warns that plays may be lost, for whichever service fell behind", async () => {
    server.use(
      http.get("*/api/v1/connectors/apple/play-polling", () =>
        HttpResponse.json({ enabled: true, interval_minutes: 15 }),
      ),
    );
    renderSync(
      makeSyncTarget({
        id: "apple:plays",
        label: "Apple Music plays",
        service: "apple",
        self_managed: true,
      }),
    );

    const card = await findCard("Apple Music plays");
    const warning = await within(card).findByText(/some may be missing/);
    expect(warning).toHaveTextContent("than Apple Music keeps");
    expect(warning).not.toHaveTextContent(/\d/);
  });

  it("says that mixd is syncing already when the user asks too", async () => {
    const said = vi.spyOn(toast, "error");
    renderSync(SPOTIFY_LIKES);
    server.use(
      http.post("*/api/v1/sync/targets/:target/run", () =>
        HttpResponse.json(
          {
            error: {
              code: "SYNC_RUNNING",
              message: "mixd is syncing Spotify likes right now.",
            },
          },
          { status: 409 },
        ),
      ),
    );

    const card = await findCard("Likes from Spotify");
    await userEvent.click(within(card).getByRole("button", { name: "Import" }));

    await waitFor(() =>
      expect(said).toHaveBeenCalledWith(
        "Failed to start Spotify likes",
        expect.objectContaining({
          description: "mixd is syncing Spotify likes right now.",
        }),
      ),
    );
  });

  it("shows the last sync of the card's own checkpoint", async () => {
    renderSync(SPOTIFY_LIKES, LIKES_EXPORT);

    const likes = await findCard("Likes from Spotify");
    expect(await within(likes).findByText("Last sync:")).toBeInTheDocument();
    expect(
      within(likes).getByText("40 likes on record, 100 on Spotify"),
    ).toBeInTheDocument();
    const loves = await findCard("Likes to Last.fm");
    expect(within(loves).queryByText(/on record/)).not.toBeInTheDocument();
  });

  it("says how many likes an export will send before it is turned on", async () => {
    renderSync(LIKES_EXPORT);

    const card = await findCard("Likes to Last.fm");
    expect(
      await within(card).findByText("1,250 likes to send"),
    ).toBeInTheDocument();
  });

  it("claims no more than that there is nothing to send", async () => {
    // Some likes can never get there, so "every like is there" can be untrue.
    renderSync(LIKES_EXPORT);
    server.use(waiting(LIKES_EXPORT, 0));

    const card = await findCard("Likes to Last.fm");
    expect(
      await within(card).findByText("No likes to send"),
    ).toBeInTheDocument();
  });

  it("asks how many likes to send when the export does more than that", async () => {
    const started = renderSync(HEARTS_EXPORT);
    const card = await findCard("Likes to Apple Music");
    const button = within(card).getByRole("button", { name: "Update likes" });
    await waitFor(() => expect(button).toBeEnabled());
    await userEvent.click(button);

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent(
      "Apple Music also adds each song to your library.",
    );
    expect(dialog).toHaveTextContent("11,570 likes to send");
    const field = within(dialog).getByLabelText("How many to send now");
    expect(field).toHaveValue(100);
    expect(started).toEqual([]);

    await userEvent.clear(field);
    expect(
      within(dialog).getByRole("button", { name: "Send likes" }),
    ).toBeDisabled();
    await userEvent.type(field, "1");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Send 1 like" }),
    );

    await waitFor(() =>
      expect(started).toEqual([
        { target: "apple:likes_export", body: { limit: 1 } },
      ]),
    );
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("has nothing to export when no like waits", async () => {
    renderSync(HEARTS_EXPORT);
    server.use(waiting(HEARTS_EXPORT, 0));

    const card = await findCard("Likes to Apple Music");
    await within(card).findByText("No likes to send");
    expect(
      within(card).getByRole("button", { name: "Update likes" }),
    ).toBeDisabled();
  });

  it("takes likes back when there is none to send", async () => {
    const started = renderSync(HEARTS_EXPORT);
    server.use(waiting(HEARTS_EXPORT, 0, 3));
    const card = await findCard("Likes to Apple Music");
    expect(
      await within(card).findByText("3 likes to take back"),
    ).toBeInTheDocument();
    await userEvent.click(
      within(card).getByRole("button", { name: "Update likes" }),
    );

    const dialog = await screen.findByRole("dialog");
    expect(
      within(dialog).queryByLabelText("How many to send now"),
    ).not.toBeInTheDocument();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Take back 3 likes" }),
    );

    await waitFor(() =>
      expect(started).toEqual([
        { target: "apple:likes_export", body: { limit: 0 } },
      ]),
    );
  });

  it("says how many likes an export sends and how many it takes back", async () => {
    renderSync(HEARTS_EXPORT);
    server.use(waiting(HEARTS_EXPORT, 312, 4));
    const card = await findCard("Likes to Apple Music");
    await within(card).findByText("312 likes to send, 4 to take back");
    await userEvent.click(
      within(card).getByRole("button", { name: "Update likes" }),
    );

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("312 likes to send, 4 to take back");
    expect(
      within(dialog).getByRole("button", {
        name: "Send 100 likes, take back 4",
      }),
    ).toBeEnabled();
  });

  it("only takes likes back when the user sends 0", async () => {
    const started = renderSync(LIKES_EXPORT);
    server.use(waiting(LIKES_EXPORT, 312, 4));
    const card = await findCard("Likes to Last.fm");
    await within(card).findByText("312 likes to send, 4 to take back");
    await userEvent.click(
      within(card).getByRole("button", { name: "Update likes" }),
    );

    const dialog = await screen.findByRole("dialog");
    const field = within(dialog).getByLabelText("How many to send now");
    expect(field).toHaveAccessibleDescription(/0 only takes likes back/);
    await userEvent.clear(field);
    expect(
      within(dialog).getByRole("button", { name: "Send likes, take back 4" }),
    ).toBeDisabled();
    await userEvent.type(field, "0");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Take back 4 likes" }),
    );

    await waitFor(() =>
      expect(started).toEqual([
        { target: "lastfm:likes_export", body: { limit: 0 } },
      ]),
    );
  });

  it.each([
    ["doesn't load", () => HttpResponse.error()],
    ["has no counts", () => HttpResponse.json([])],
  ])(
    "sends no likes when the sync history %s, and says why",
    async (_, answer) => {
      const started = renderSync(LIKES_EXPORT);
      server.use(
        http.get("*/api/v1/imports/checkpoints", answer),
        http.get("*/api/v1/sync/schedules/:target", () =>
          HttpResponse.json({}, { status: 404 }),
        ),
      );

      const card = await findCard("Likes to Last.fm");
      expect(
        await within(card).findByText(
          "Couldn't count the likes to send and take back. Reload the page to update them.",
        ),
      ).toBeInTheDocument();
      expect(
        within(card).getByRole("button", { name: "Update likes" }),
      ).toBeDisabled();

      await openSchedule(card);
      await userEvent.click(
        within(card).getByRole("button", { name: "Schedule" }),
      );
      const dialog = await screen.findByRole("dialog");
      expect(dialog).toHaveTextContent("Couldn't count the likes");
      expect(
        within(dialog).getByRole("button", { name: "Save schedule" }),
      ).toBeDisabled();
      expect(started).toEqual([]);
    },
  );

  it("has one choice per service, and both directions follow it", async () => {
    const saved = keepLikeMeans({ lastfm: "star", spotify: "yah" });
    renderSync(SPOTIFY_LIKES, SPOTIFY_EXPORT, LIKES_EXPORT);
    const card = await screen.findByRole("region", { name: "Spotify likes" });
    const choice = within(card).getByRole("group", {
      name: "A like on Spotify means",
    });
    await waitFor(() =>
      expect(within(choice).getByRole("radio", { name: "Yah" })).toBeChecked(),
    );
    const from = await findCard("Likes from Spotify");
    const to = await findCard("Likes to Spotify");
    expect(card).toContainElement(from);
    expect(card).toContainElement(to);
    expect(from).toHaveTextContent("makes the song at least a Yah here");
    expect(to).toHaveTextContent("Your Yahs and Stars get a like on Spotify");

    await userEvent.click(within(choice).getByRole("radio", { name: "Star" }));

    await waitFor(() =>
      expect(saved).toEqual([{ like_means: { spotify: "star" } }]),
    );
    expect(within(choice).getByRole("radio", { name: "Star" })).toBeChecked();
    expect(from).toHaveTextContent("makes the song a Star here");
    expect(to).toHaveTextContent("Your Stars get a like on Spotify");
    expect(to).toHaveTextContent("any song Nah or Skip");
  });

  it("speaks only of sending for a service whose likes mixd can't read", async () => {
    keepLikeMeans({ lastfm: "star" });
    renderSync(LIKES_EXPORT);

    const card = await screen.findByRole("region", { name: "Last.fm likes" });
    expect(
      await within(card).findByText(/Your Stars get a like on Last.fm/),
    ).toBeInTheDocument();
    expect(
      within(card).queryByText("Likes from Last.fm"),
    ).not.toBeInTheDocument();
  });

  it("offers no more likes than wait", async () => {
    renderSync(HEARTS_EXPORT);
    server.use(waiting(HEARTS_EXPORT, 7));
    const card = await findCard("Likes to Apple Music");
    const button = within(card).getByRole("button", { name: "Update likes" });
    await waitFor(() => expect(button).toBeEnabled());
    await userEvent.click(button);

    const dialog = await screen.findByRole("dialog");
    const field = within(dialog).getByLabelText("How many to send now");
    expect(field).toHaveValue(7);
    await userEvent.clear(field);
    await userEvent.type(field, "8");
    expect(
      within(dialog).getByRole("button", { name: "Send likes" }),
    ).toBeDisabled();
  });

  it("asks before every export, also one without a note", async () => {
    const started = renderSync(LIKES_EXPORT);
    const card = await findCard("Likes to Last.fm");
    await within(card).findByText("1,250 likes to send");

    await userEvent.click(
      within(card).getByRole("button", { name: "Update likes" }),
    );
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("1,250 likes to send");
    expect(started).toEqual([]);
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Send 100 likes" }),
    );

    await waitFor(() =>
      expect(started).toEqual([
        { target: "lastfm:likes_export", body: { limit: 100 } },
      ]),
    );
  });

  it("says why the meaning of a like can't change when it doesn't load", async () => {
    server.use(http.get("*/api/v1/settings", () => HttpResponse.error()));
    renderSync(LIKES_EXPORT);

    const card = await screen.findByRole("region", { name: "Last.fm likes" });
    expect(
      await within(card).findByText(
        "Couldn't load what a like means. Reload the page to change it.",
      ),
    ).toBeInTheDocument();
    expect(within(card).getByRole("radio", { name: "Star" })).toBeDisabled();
    expect(card).not.toHaveTextContent(/Your (Yahs|Stars)/);
  });

  it("asks nothing when the user moves a schedule that runs already", async () => {
    const saved: unknown[] = [];
    renderSync(LIKES_EXPORT);
    server.use(
      http.get("*/api/v1/sync/schedules/:target", () =>
        HttpResponse.json({
          id: "s-1",
          schedule_type: "daily",
          hour: 7,
          minute: 0,
          day_of_week: null,
          timezone: "UTC",
          status: "enabled",
          next_run_at: "2026-12-29T07:00:00Z",
        }),
      ),
      http.put("*/api/v1/sync/schedules/:target", async ({ request }) => {
        saved.push(await request.json());
        return HttpResponse.json({});
      }),
    );
    const card = await findCard("Likes to Last.fm");
    await userEvent.click(
      await within(card).findByRole("button", { name: "Edit schedule" }),
    );
    await userEvent.click(
      within(card).getByRole("button", { name: "Update schedule" }),
    );

    await waitFor(() => expect(saved).toHaveLength(1));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("says what a schedule of such an export does before it saves it", async () => {
    const saved: unknown[] = [];
    renderSync(HEARTS_EXPORT);
    server.use(
      http.get("*/api/v1/sync/schedules/:target", () =>
        HttpResponse.json({}, { status: 404 }),
      ),
      http.put("*/api/v1/sync/schedules/:target", async ({ request }) => {
        saved.push(await request.json());
        return HttpResponse.json({});
      }),
    );
    const card = await findCard("Likes to Apple Music");
    await within(card).findByText("11,570 likes to send");
    await openSchedule(card);
    await userEvent.click(
      within(card).getByRole("button", { name: "Schedule" }),
    );

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent(
      "Apple Music also adds each song to your library.",
    );
    expect(dialog).toHaveTextContent("Now: 11,570 likes to send.");
    expect(saved).toEqual([]);
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Save schedule" }),
    );

    await waitFor(() => expect(saved).toHaveLength(1));
  });

  it("starts with the first mode and imports in the one the user picks", async () => {
    const started = renderSync(LASTFM_PLAYS);
    const card = await findCard("Last.fm plays");
    expect(
      screen.getByRole("radio", { name: /since last import/i }),
    ).toBeChecked();

    await userEvent.click(screen.getByRole("radio", { name: /full/i }));
    await userEvent.click(within(card).getByRole("button", { name: "Import" }));

    await waitFor(() =>
      expect(started).toEqual([
        { target: "lastfm:plays", body: { mode: "full" } },
      ]),
    );
  });

  it("asks for a new start once, then goes back to what is new", async () => {
    const started = renderSync(SPOTIFY_LIKES);
    const card = await findCard("Likes from Spotify");
    const again = await within(card).findByLabelText(
      "Re-import entire library",
    );
    const run = within(card).getByRole("button", { name: "Import" });

    await userEvent.click(again);
    await userEvent.click(run);
    await waitFor(() => expect(again).not.toBeChecked());
    await userEvent.click(run);

    await waitFor(() =>
      expect(started.map((run) => run.body)).toEqual([{ force: true }, {}]),
    );
  });

  it("says so when the list of syncs doesn't load", async () => {
    server.use(
      http.get("*/api/v1/imports/checkpoints", () => HttpResponse.json([])),
      http.get("*/api/v1/sync/targets", () => HttpResponse.error()),
    );
    renderWithProviders(<Sync />);

    expect(
      await screen.findByText("Couldn't load your syncs"),
    ).toBeInTheDocument();
  });

  it("blocks only the sync whose permission is missing", async () => {
    renderSync(
      { ...SPOTIFY_PLAYS, connection: "scope_missing" },
      SPOTIFY_LIKES,
    );

    const plays = await findCard("Spotify plays");
    expect(
      within(plays).getByText(
        /Reconnect Spotify in Integrations to give the permission to import/,
      ),
    ).toBeInTheDocument();
    expect(
      within(plays).getByRole("button", { name: "Import" }),
    ).toBeDisabled();
    // A scope gap must not read as "Spotify is broken".
    const likes = await findCard("Likes from Spotify");
    expect(within(likes).getByRole("button", { name: "Import" })).toBeEnabled();
  });

  it("names the connect step for a sync with no credential", async () => {
    renderSync({ ...LIKES_EXPORT, connection: "not_connected" });

    // The copy names the action that unblocks the card, and matches the verb on
    // its own button — this card updates likes, it does not import.
    const card = await findCard("Likes to Last.fm");
    expect(
      within(card).getByText(
        "Connect Last.fm in Integrations to update likes.",
      ),
    ).toBeInTheDocument();
    expect(
      within(card).getByRole("button", { name: "Update likes" }),
    ).toBeDisabled();
  });

  it("toasts a foreground partial run as completed-with-issues, not success", async () => {
    // The live stream reports a partial run as `completed` (the backend maps it
    // onto the complete event) with the failure count in `counts.errors`. If the
    // card ignores that count, a run that lost tracks gets a bare green toast —
    // strictly less informative than the red one it replaced.
    mockProgress = {
      status: "completed",
      current: 100,
      total: 100,
      message: "Complete",
      description: null,
      completionPercentage: 100,
      itemsPerSecond: null,
      etaSeconds: null,
      counts: { track_plays: 98, errors: 2 },
      subOperation: null,
      subOperationHistory: {},
    };
    renderSync(LASTFM_PLAYS);

    const historyCard = await findCard("Last.fm plays");
    await userEvent.click(
      within(historyCard).getByRole("button", { name: "Import" }),
    );

    await waitFor(() => {
      expect(mockRunCompleted).toHaveBeenCalledWith(
        expect.objectContaining({
          operationType: "sync:lastfm:plays",
          issueCount: 2,
          failed: false,
          runId: "run-1",
        }),
      );
    });
  });

  it("does not double-announce a run the global watcher already claimed", async () => {
    __resetRunToastLedger();
    // Simulate the watcher winning the race for this run's toast.
    const { claimRunToast } = await import("#/lib/operation-toast-ledger");
    claimRunToast("run-1");
    mockProgress = {
      status: "completed",
      current: 1,
      total: 1,
      message: "Complete",
      description: null,
      completionPercentage: 100,
      itemsPerSecond: null,
      etaSeconds: null,
      counts: { track_plays: 1 },
      subOperation: null,
      subOperationHistory: {},
    };
    renderSync(LASTFM_PLAYS);

    const historyCard = await findCard("Last.fm plays");
    await userEvent.click(
      within(historyCard).getByRole("button", { name: "Import" }),
    );

    await new Promise((r) => setTimeout(r, 20));
    // Scoped to this run: the shared progress mock is returned to every card on
    // the page, and the export card legitimately announces its own drain.
    expect(
      mockRunCompleted.mock.calls.filter(
        ([call]) => (call as { runId?: string }).runId === "run-1",
      ),
    ).toHaveLength(0);
  });
});

// ─── Spotify GDPR import queue ──────────────────────────────────

type QueueEntry = {
  filename: string;
  position: number;
  status: string;
  operation_id: string | null;
  run_id: string | null;
  size_bytes?: number;
  started_at?: string;
  settled_at?: string;
  counts?: Record<string, unknown>;
};

function queueJson(entries: QueueEntry[]) {
  return {
    queue: {
      queue_id: "queue-1",
      // One id for the whole export — the card attaches to this and never to a
      // per-file id, which is what removes the gap between files.
      operation_id: "drain-op",
      started_at: "2026-08-09T10:00:00Z",
      entries,
    },
  };
}

function useQueueHandler(...states: QueueEntry[][]) {
  // Serve each state once, then repeat the last — the component's poll is the
  // only thing that advances it, so chip movement is provably refetch-driven.
  let call = 0;
  server.use(
    http.get("*/api/v1/imports/spotify/history/queue", () => {
      const state = states[Math.min(call, states.length - 1)];
      call += 1;
      return HttpResponse.json(queueJson(state));
    }),
  );
}

describe("Spotify history import queue", () => {
  it("rebuilds the per-file rows from the queue endpoint after a reload", async () => {
    // No POST happens in this test: the mounted page finding a mid-drain
    // queue on the server IS the reload re-attach.
    useQueueHandler([
      {
        filename: "history-2019.json",
        position: 0,
        status: "complete",
        operation_id: "op-a",
        run_id: "run-a",
      },
      {
        filename: "history-2020.json",
        position: 1,
        status: "running",
        operation_id: "op-b",
        run_id: "run-b",
      },
      {
        filename: "history-2021.json",
        position: 2,
        status: "queued",
        operation_id: null,
        run_id: null,
      },
    ]);
    renderSync();

    expect(await screen.findByText("history-2019.json")).toBeInTheDocument();
    expect(screen.getByText("history-2020.json")).toBeInTheDocument();
    expect(screen.getByText("history-2021.json")).toBeInTheDocument();
    expect(screen.getByText("Importing 2 of 3 files")).toBeInTheDocument();
    expect(screen.getByLabelText("Complete")).toBeInTheDocument();
    expect(screen.getByLabelText("Running")).toBeInTheDocument();
    expect(screen.getByLabelText("Queued")).toBeInTheDocument();

    // The card attached to the DRAIN, not to whichever file is running. A
    // per-file id would have to be swapped at each handover, and the card is
    // attached to nothing while that happens.
    await waitFor(() => {
      expect(seenOperationIds).toContain("drain-op");
    });
    expect(seenOperationIds).not.toContain("op-b");
  });

  it("keeps one stream and one monotonic count as the queue advances", async () => {
    // The regression this whole design exists for: the old card derived its
    // stream id from whichever file was running, so every advance reset it to
    // null and blanked the view. Here the id must never change.
    useQueueHandler(
      [
        {
          filename: "a.json",
          position: 0,
          status: "running",
          operation_id: "op-a",
          run_id: "run-a",
        },
        {
          filename: "b.json",
          position: 1,
          status: "queued",
          operation_id: null,
          run_id: null,
        },
      ],
      [
        {
          filename: "a.json",
          position: 0,
          status: "error",
          operation_id: "op-a",
          run_id: "run-a",
        },
        {
          filename: "b.json",
          position: 1,
          status: "running",
          operation_id: "op-b",
          run_id: "run-b",
        },
      ],
    );
    renderSync();

    expect(await screen.findByText("a.json")).toBeInTheDocument();
    expect(screen.getByText("Importing 1 of 2 files")).toBeInTheDocument();

    // The poll picks up the server's new state: the failed file says so, the
    // queue visibly continues, and the count moves forward rather than back.
    await waitFor(
      () => {
        expect(screen.getByText(/Failed/)).toBeInTheDocument();
        expect(screen.getByText("Importing 2 of 2 files")).toBeInTheDocument();
      },
      { timeout: 4000 },
    );

    // A failure mid-drain does not turn the header into a verdict — eight more
    // files could still be on their way through.
    expect(screen.getByText(/1 failed/)).toBeInTheDocument();
    // One id, start to finish. No re-attach, so no gap.
    expect(new Set(seenOperationIds.filter(Boolean))).toEqual(
      new Set(["drain-op"]),
    );
  });

  it("Cancel remaining sends the DELETE for not-yet-started files", async () => {
    useQueueHandler([
      {
        filename: "a.json",
        position: 0,
        status: "running",
        operation_id: "op-a",
        run_id: "run-a",
      },
      {
        filename: "b.json",
        position: 1,
        status: "queued",
        operation_id: null,
        run_id: null,
      },
    ]);
    const deleteCalls: number[] = [];
    server.use(
      http.delete("*/api/v1/imports/spotify/history/queue", () => {
        deleteCalls.push(1);
        return HttpResponse.json(
          queueJson([
            {
              filename: "a.json",
              position: 0,
              status: "running",
              operation_id: "op-a",
              run_id: "run-a",
            },
            {
              filename: "b.json",
              position: 1,
              status: "cancelled",
              operation_id: null,
              run_id: null,
            },
          ]),
        );
      }),
    );
    renderSync();

    await userEvent.click(
      await screen.findByRole("button", { name: /cancel 1 remaining file/i }),
    );

    await waitFor(() => {
      expect(deleteCalls).toHaveLength(1);
    });
  });
});
