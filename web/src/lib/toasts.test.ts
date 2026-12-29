import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "#/api/client";
import {
  connectErrorMessage,
  formatApiError,
  issueCountFromCounts,
  type ToastAction,
  toasts,
} from "./toasts";

// Mock sonner so we can assert the rendered title (which encodes primaryCount).
vi.mock("sonner", () => ({
  toast: Object.assign(vi.fn(), {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
    promise: vi.fn(),
  }),
}));

import { toast } from "sonner";

const noop = () => {};

/**
 * Pins `primaryCount`'s reconciled key map to the REAL backend `summary_metrics`
 * names. These were all dead (no producer) before v0.8.5 — a future backend rename
 * must break a test here, not silently degrade every toast to "… complete".
 */
describe("toasts.runCompleted — primaryCount key reconciliation", () => {
  beforeEach(() => vi.clearAllMocks());

  it.each([
    ["sync:lastfm:plays", { track_plays: 7 }, "Imported 7 plays"],
    ["import_play_file", { track_plays: 3 }, "Imported 3 plays"],
    ["sync:spotify:likes", { imported: 5 }, "Imported 5 likes"],
    ["sync:lastfm:likes_export", { exported: 2 }, "Sent 2 likes"],
    ["sync:lastfm:likes_export", { exported: 0 }, "Already up to date"],
    [
      "sync:spotify:playlist_rules",
      { preferences_applied: 0 },
      "Already up to date",
    ],
  ] as const)(
    "%s reads its real metric key → %s",
    (operationType, counts, expectedTitle) => {
      toasts.runCompleted({
        operationType,
        counts,
        issueCount: 0,
        runId: null,
        onNavigate: noop,
      });
      expect(toast.success).toHaveBeenCalledWith(
        expectedTitle,
        expect.anything(),
      );
    },
  );

  it("falls back to the generic title when no known key is present", () => {
    toasts.runCompleted({
      operationType: "sync:spotify:likes",
      counts: { not_a_real_key: 99 },
      issueCount: 0,
      runId: null,
      onNavigate: noop,
    });
    expect(toast.success).toHaveBeenCalledWith(
      "Already up to date",
      expect.anything(),
    );
  });

  it("falls back to 0/generic title on an empty counts payload", () => {
    toasts.runCompleted({
      operationType: "import_play_file",
      counts: {},
      issueCount: 0,
      runId: null,
      onNavigate: noop,
    });
    expect(toast.success).toHaveBeenCalledWith(
      "Import complete",
      expect.anything(),
    );
  });

  it("uses a generic title for an operation type with no dedicated title", () => {
    const run = {
      operationType: "some_future_operation",
      counts: {},
      issueCount: 0,
      runId: "run-1",
      onNavigate: noop,
    };
    toasts.runCompleted({ ...run, failed: true });
    toasts.runCompleted(run);
    expect(toast.error).toHaveBeenCalledWith(
      "Operation failed",
      expect.anything(),
    );
    expect(toast.success).toHaveBeenCalledWith(
      "Operation complete",
      expect.anything(),
    );
  });

  it("a completed run carrying errors toasts as a warning with View log", () => {
    const onNavigate = vi.fn();
    // The live stream has no `partial` event — `counts.errors` is the whole
    // signal, so this path must not resolve to `toast.success`.
    toasts.runCompleted({
      operationType: "sync:lastfm:plays",
      counts: { track_plays: 98, errors: 2 },
      issueCount: issueCountFromCounts({ track_plays: 98, errors: 2 }),
      runId: "run-1",
      onNavigate,
    });
    expect(toast.success).not.toHaveBeenCalled();
    expect(toast.warning).toHaveBeenCalledWith(
      "Imported 98 plays",
      expect.objectContaining({
        description: "2 items had issues",
        action: expect.objectContaining({ label: "View log" }),
      }),
    );
    const [, shown = {}] = vi.mocked(toast.warning).mock.lastCall ?? [];
    (shown.action as ToastAction).onClick(new MouseEvent("click") as never);
    expect(onNavigate).toHaveBeenCalledWith("/settings/activity?run=run-1");
  });

  it.each([
    // Every playlist was skipped.
    [
      "sync:spotify:playlist_rules",
      { errors: 3 },
      false,
      "Spotify playlist rules: nothing changed",
    ],
    [
      "sync:lastfm:likes_export",
      { exported: 0, errors: 1 },
      false,
      "Likes to Last.fm: nothing changed",
    ],
    [
      "sync:lastfm:plays",
      { track_plays: 0, errors: 1 },
      false,
      "Last.fm plays: nothing changed",
    ],
    ["sync:spotify:playlist_rules", {}, true, "Spotify playlist rules failed"],
    ["sync:spotify:likes", { imported: 0 }, true, "Spotify likes failed"],
    // What a failed run did before it stopped still counts.
    [
      "sync:spotify:playlist_rules",
      { preferences_applied: 2 },
      true,
      "Rated 2 songs",
    ],
  ] as const)(
    "never calls a run up to date when its work failed: %s %o",
    (operationType, counts, failed, title) => {
      toasts.runCompleted({
        operationType,
        counts,
        issueCount: issueCountFromCounts(counts),
        runId: "run-1",
        failed,
        onNavigate: noop,
      });
      expect(failed ? toast.error : toast.warning).toHaveBeenCalledWith(
        title,
        expect.anything(),
      );
    },
  );

  it("uses the supplied action override instead of the default View log", () => {
    const onRetry = vi.fn();
    toasts.runCompleted({
      operationType: "import_connector_playlists",
      counts: {},
      issueCount: 2,
      runId: "run-1",
      failed: true,
      onNavigate: noop,
      action: { label: "Retry failed only", onClick: onRetry },
    });
    expect(toast.error).toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({
        action: expect.objectContaining({ label: "Retry failed only" }),
      }),
    );
  });
});

describe("connectErrorMessage", () => {
  it("uses the ApiError message", () => {
    const err = new ApiError(400, "CONNECTOR_INVALID_TOKEN", "Bad token");
    expect(connectErrorMessage(err)).toBe("Bad token");
  });

  it("falls back to a generic message for any other truthy error", () => {
    expect(connectErrorMessage(new Error("boom"))).toBe(
      "Something went wrong. Please try again.",
    );
    expect(connectErrorMessage("plain string")).toBe(
      "Something went wrong. Please try again.",
    );
  });

  it("returns null when there is no error", () => {
    expect(connectErrorMessage(null)).toBeNull();
    expect(connectErrorMessage(undefined)).toBeNull();
  });
});

describe("formatApiError", () => {
  it.each([
    ["CONNECTOR_NOT_CONNECTED", "Not connected"],
    ["CONNECTOR_RECONNECT", "Reconnect needed"],
    ["CONNECTOR_SCOPE_MISSING", "Reconnect needed"],
  ])("says for %s what to do about the connection", (code, title) => {
    const said = "Reconnect Last.fm in Settings → Integrations.";

    expect(formatApiError(new ApiError(409, code, said))).toEqual({
      title,
      description: said,
    });
  });
});

describe("issueCountFromCounts", () => {
  it.each([
    [{ errors: 3 }, 3],
    [{ errors: 0 }, 0],
    [{ track_plays: 10 }, 0],
    [{ errors: "2" }, 0], // non-numeric payload is not a count
    [null, 0],
  ] as const)("%o → %i", (counts, expected) => {
    expect(issueCountFromCounts(counts)).toBe(expected);
  });
});
