import { ReactFlowProvider } from "@xyflow/react";
import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it } from "vitest";

import { useEditorStore } from "#/stores/editor-store";
import { server } from "#/test/setup";
import { renderWithProviders, screen, userEvent } from "#/test/test-utils";

import { NodePalette } from "./NodePalette";

afterEach(() => useEditorStore.getState().resetWorkflow());

describe("NodePalette", () => {
  it("adds the chosen node to the right of the last one from the keyboard", async () => {
    server.use(
      http.get("*/api/v1/workflows/nodes", () =>
        HttpResponse.json([
          {
            type: "sorter.by_title",
            category: "sorter",
            description: "Order by title",
          },
        ]),
      ),
    );
    useEditorStore
      .getState()
      .addNode("source.preferred_tracks", { x: 900, y: 40 });
    useEditorStore.getState().addNode("filter.by_plays", { x: 100, y: 0 });
    renderWithProviders(
      <ReactFlowProvider>
        <NodePalette />
      </ReactFlowProvider>,
    );

    (await screen.findByRole("button", { name: /by title/ })).focus();
    await userEvent.keyboard("{Enter}");

    const added = useEditorStore.getState().nodes.at(-1);
    expect(added?.data.nodeType).toBe("sorter.by_title");
    expect(added?.position.x).toBeGreaterThan(900);
    expect(added?.position.y).toBe(40);
  });
});
