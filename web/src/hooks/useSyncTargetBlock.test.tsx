import { QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { describe, expect, it } from "vitest";

import type { SyncTargetSchema } from "#/api/generated/model";
import { createTestQueryClient } from "#/test/query-utils";
import { server } from "#/test/setup";

import { useSyncTargetBlock } from "./useSyncTargetBlock";

function target(overrides: Partial<SyncTargetSchema> = {}): SyncTargetSchema {
  return {
    id: "spotify:plays",
    label: "Spotify recent plays",
    service: "spotify",
    self_managed: true,
    connection: "usable",
    ...overrides,
  };
}

function mockTargets(...targets: SyncTargetSchema[]) {
  server.use(
    http.get("*/api/v1/sync/targets", () =>
      HttpResponse.json({ data: targets }),
    ),
  );
}

function wrapper() {
  const queryClient = createTestQueryClient();
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
}

function renderBlock() {
  return renderHook(() => useSyncTargetBlock("spotify:plays", "import").block, {
    wrapper: wrapper(),
  });
}

describe("useSyncTargetBlock", () => {
  it.each([
    ["not_connected", "Connect Spotify in Integrations to import."],
    ["reconnect", "Reconnect Spotify in Integrations to import."],
    [
      "scope_missing",
      "Reconnect Spotify in Integrations to give the permission to import.",
    ],
  ] as const)("says what unblocks a target that is %s", async (state, text) => {
    mockTargets(target({ connection: state }));

    const { result } = renderBlock();

    await waitFor(() => expect(result.current?.text).toBe(text));
  });

  it("blocks neither a usable target nor one the server does not list", async () => {
    mockTargets(
      target(),
      target({
        id: "lastfm:plays",
        service: "lastfm",
        connection: "not_connected",
      }),
    );

    const { result } = renderHook(
      () => ({
        usable: useSyncTargetBlock("spotify:plays", "import").block,
        unlisted: useSyncTargetBlock("spotify:likes", "import").block,
        // A blocked sibling proves that the list has arrived, so the nulls are
        // verdicts.
        blocked: useSyncTargetBlock("lastfm:plays", "import").block,
      }),
      { wrapper: wrapper() },
    );

    await waitFor(() => expect(result.current.blocked).not.toBeNull());
    expect(result.current.usable).toBeNull();
    expect(result.current.unlisted).toBeNull();
  });

  it("blocks nothing while the target list is still loading", () => {
    mockTargets(target({ connection: "not_connected" }));

    const { result } = renderBlock();

    expect(result.current).toBeNull();
  });
});
