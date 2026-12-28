import { afterEach, describe, expect, it, vi } from "vitest";

import type { NowPlayingSchema } from "#/api/generated/model/nowPlayingSchema";
import { NOTHING_PLAYS, nowPlaying } from "#/test/now-playing";

import { getStoredFolded, positionAt } from "./now-playing";

const fiveSecondsAfter = (answer: NowPlayingSchema) =>
  positionAt({ answer, readAt: 1_000 }, 6_000);

describe("positionAt", () => {
  it("counts on while the song plays, and stands still while it is paused", () => {
    expect(fiveSecondsAfter(nowPlaying())).toBe(47_000);
    expect(fiveSecondsAfter(nowPlaying({ state: "paused" }))).toBe(42_000);
  });

  it("stops at the end of the song", () => {
    expect(fiveSecondsAfter(nowPlaying({ progress_ms: 198_000 }))).toBe(
      200_000,
    );
  });

  it("counts on when the length or the item is not known", () => {
    expect(fiveSecondsAfter(nowPlaying({ item: { duration_ms: null } }))).toBe(
      47_000,
    );
    expect(
      fiveSecondsAfter({
        ...NOTHING_PLAYS,
        state: "playing",
        progress_ms: 42_000,
      }),
    ).toBe(47_000);
  });
});

describe("getStoredFolded", () => {
  afterEach(() => vi.restoreAllMocks());

  it("starts with an open bar when the browser blocks storage", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("Denied", "SecurityError");
    });

    expect(getStoredFolded()).toBe(false);
  });
});
