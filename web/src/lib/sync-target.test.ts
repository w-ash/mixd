import { describe, expect, it } from "vitest";

import { makeSyncTarget } from "#/test/factories";

import { SYNC_KIND_COPY, syncTargetBlock } from "./sync-target";

describe("SYNC_KIND_COPY", () => {
  it.each(Object.entries(SYNC_KIND_COPY))(
    "%s: the card names the service that it is about",
    (_, copy) => {
      expect(copy.describe("Tidal")).toContain("Tidal");
    },
  );
});

describe("syncTargetBlock", () => {
  it.each([
    ["not_connected", "Connect Last.fm in Integrations to export."],
    ["reconnect", "Reconnect Last.fm in Integrations to export."],
    [
      "scope_missing",
      "Reconnect Last.fm in Integrations to give the permission to export.",
    ],
  ] as const)("says what unblocks a target that is %s", (connection, text) => {
    expect(
      syncTargetBlock(makeSyncTarget({ connection }), "Export")?.text,
    ).toBe(text);
  });

  it("does not block a target that is usable", () => {
    expect(syncTargetBlock(makeSyncTarget(), "Import")).toBeNull();
  });
});
