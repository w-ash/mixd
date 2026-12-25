import { describe, expect, it } from "vitest";

import { makeSyncTarget } from "#/test/factories";

import { syncTargetBlock } from "./sync-target";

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
