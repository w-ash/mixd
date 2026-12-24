import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import type { OperationRunSummarySchema } from "#/api/generated/model";
import { makeOperationRunSummary } from "#/test/factories";
import { server } from "#/test/setup";
import { renderWithProviders, screen } from "#/test/test-utils";

import { ActiveOperationsBadge } from "./ActiveOperationsBadge";

function running(
  id: string,
  workflow: OperationRunSummarySchema["workflow"] = null,
): OperationRunSummarySchema {
  return makeOperationRunSummary({
    id,
    operation_type: workflow ? "workflow_run" : "import_lastfm_history",
    status: "running",
    workflow,
  });
}

describe("ActiveOperationsBadge", () => {
  it.each([
    ["the one run", "1 operation", "/settings/activity?run=a", [running("a")]],
    [
      "the page of the one workflow run",
      "1 operation",
      "/workflows/w/runs/b",
      [running("b", { workflow_id: "w", name: "Mix", run_number: 1 })],
    ],
    [
      "the list when more than one runs",
      "2 operations",
      "/settings/activity",
      [running("a"), running("b")],
    ],
  ])("leads to %s", async (_, count, href, data) => {
    server.use(
      http.get("*/api/v1/operation-runs", () =>
        HttpResponse.json({ data, limit: 20, next_cursor: null }),
      ),
    );
    renderWithProviders(<ActiveOperationsBadge />);

    expect(
      await screen.findByRole("link", { name: `${count} running` }),
    ).toHaveAttribute("href", href);
  });
});
