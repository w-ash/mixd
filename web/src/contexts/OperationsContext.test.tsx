import { useQuery } from "@tanstack/react-query";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { OperationRunSummarySchema } from "#/api/generated/model";
import {
  __resetRunToastLedger,
  claimRunToast,
} from "#/lib/operation-toast-ledger";
import { Activity } from "#/pages/settings/Activity";
import { server } from "#/test/setup";
import { renderWithProviders, screen, waitFor } from "#/test/test-utils";

import { OperationsProvider } from "./OperationsContext";

// Drive the polled "active operations" list deterministically.
let mockActiveOps: OperationRunSummarySchema[] = [];
vi.mock("#/hooks/useActiveOperations", () => ({
  useActiveOperations: () => ({ data: mockActiveOps }),
}));

// Auth gate is bypassed in tests (truthy session → polling on); the build-time
// `authEnabled` is false in the test env anyway, so this is belt-and-braces.
vi.mock("@neondatabase/auth/react/ui", () => ({
  useAuthenticate: () => ({ data: { user: { id: "u" } } }),
}));

// The toast call IS the watcher's output; sonner renders nothing into this
// headless tree, so spy on the one toast the provider raises.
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

function runningRow(
  id: string,
  operationId: string,
): OperationRunSummarySchema {
  return {
    id,
    operation_id: operationId,
    operation_type: "import_connector_playlists",
    started_at: "2026-06-23T00:00:00Z",
    ended_at: null,
    status: "running",
    counts: {},
    issue_count: 0,
    retryable: false,
    initiated_by: "manual",
    touched: [],
  };
}

/** Stub the per-run detail endpoint with a given terminal status. */
function stubDetail(
  runId: string,
  status: string,
  {
    issues = [],
    retryable = false,
  }: { issues?: object[]; retryable?: boolean } = {},
) {
  server.use(
    http.get(`*/api/v1/operation-runs/${runId}`, () =>
      HttpResponse.json({
        id: runId,
        operation_id: `op-${runId}`,
        operation_type: "import_connector_playlists",
        started_at: "2026-06-23T00:00:00Z",
        ended_at: "2026-06-23T00:01:00Z",
        status,
        counts: {},
        issues,
        retryable,
      }),
    ),
  );
}

beforeEach(() => {
  mockActiveOps = [];
  mockRunCompleted.mockReset();
  __resetRunToastLedger();
});
afterEach(() => {
  vi.restoreAllMocks();
});

describe("OperationsProvider refresh", () => {
  it("refetches what a run that ended says it changed", async () => {
    stubDetail("run-9", "complete");
    let artistReads = 0;
    function ArtistCount() {
      useQuery({
        queryKey: ["/api/v1/artists"],
        queryFn: () => ++artistReads,
        staleTime: Number.POSITIVE_INFINITY,
      });
      return null;
    }
    const tree = (
      <OperationsProvider>
        <ArtistCount />
      </OperationsProvider>
    );
    mockActiveOps = [{ ...runningRow("run-9", "op-9"), touched: ["plays"] }];
    const { rerender } = renderWithProviders(tree);
    await waitFor(() => expect(artistReads).toBe(1));

    mockActiveOps = [];
    rerender(
      <OperationsProvider>
        <ArtistCount />
      </OperationsProvider>,
    );

    await waitFor(() => expect(artistReads).toBe(2));
  });
});

describe("OperationsProvider terminal surfacing", () => {
  it("announces a failure (retryable → Retry action) when a run errors", async () => {
    stubDetail("run-1", "error", {
      issues: [{ connector_playlist_identifier: "pl1" }],
      retryable: true,
    });
    mockActiveOps = [runningRow("run-1", "op-1")];
    const { rerender } = renderWithProviders(
      <OperationsProvider>{null}</OperationsProvider>,
    );

    // run-1 leaves the running set → terminal status resolved as error.
    mockActiveOps = [];
    rerender(<OperationsProvider>{null}</OperationsProvider>);

    await waitFor(() => {
      expect(mockRunCompleted).toHaveBeenCalledWith(
        expect.objectContaining({
          runId: "run-1",
          failed: true,
          action: expect.objectContaining({ label: "Retry failed only" }),
        }),
      );
    });
  });

  // A partial run finished, so it is not a failure: it earns the warning toast
  // through its issue count, not the error one.
  it.each([
    ["complete", [], 0],
    ["partial", [{ connector_playlist_identifier: "pl1" }], 1],
  ])(
    "announces a %s run as finished, with its issue count and no retry",
    async (status, issues, issueCount) => {
      stubDetail("run-2", status, { issues });
      mockActiveOps = [runningRow("run-2", "op-2")];
      const { rerender } = renderWithProviders(
        <OperationsProvider>{null}</OperationsProvider>,
      );

      mockActiveOps = [];
      rerender(<OperationsProvider>{null}</OperationsProvider>);

      await waitFor(() => {
        expect(mockRunCompleted).toHaveBeenCalledWith(
          expect.objectContaining({
            runId: "run-2",
            failed: false,
            issueCount,
            action: undefined,
          }),
        );
      });
    },
  );

  it("does not announce a cancelled/superseded run", async () => {
    stubDetail("run-4", "cancelled");
    mockActiveOps = [runningRow("run-4", "op-4")];
    const { rerender } = renderWithProviders(
      <OperationsProvider>{null}</OperationsProvider>,
    );

    mockActiveOps = [];
    rerender(<OperationsProvider>{null}</OperationsProvider>);

    await new Promise((r) => setTimeout(r, 20));
    expect(mockRunCompleted).not.toHaveBeenCalled();
  });

  it("skips a run already claimed by a foreground card", async () => {
    stubDetail("run-3", "error", {
      issues: [{ connector_playlist_identifier: "pl1" }],
    });
    // A foreground card claimed this run's toast first.
    claimRunToast("run-3");

    mockActiveOps = [runningRow("run-3", "op-3")];
    const { rerender } = renderWithProviders(
      <OperationsProvider>{null}</OperationsProvider>,
    );
    mockActiveOps = [];
    rerender(<OperationsProvider>{null}</OperationsProvider>);

    await new Promise((r) => setTimeout(r, 20));
    expect(mockRunCompleted).not.toHaveBeenCalled();
  });
});

describe("OperationsProvider and the activity list", () => {
  function serveList(rows: OperationRunSummarySchema[]) {
    server.use(
      http.get("*/api/v1/operation-runs", () =>
        HttpResponse.json({ data: rows, limit: 20, next_cursor: null }),
      ),
    );
  }

  it("shows a run that starts and then ends elsewhere, without a reload", async () => {
    // No operation id: a scheduled run has no stream to report its end.
    const run = { ...runningRow("run-5", "op-5"), operation_id: null };
    stubDetail("run-5", "complete");
    serveList([]);
    const { rerender } = renderWithProviders(
      <OperationsProvider>
        <Activity />
      </OperationsProvider>,
    );
    expect(await screen.findByText("No activity yet")).toBeInTheDocument();

    serveList([run]);
    mockActiveOps = [run];
    rerender(
      <OperationsProvider>
        <Activity />
      </OperationsProvider>,
    );
    expect(await screen.findByText("Running")).toBeInTheDocument();

    serveList([{ ...run, status: "complete" }]);
    mockActiveOps = [];
    rerender(
      <OperationsProvider>
        <Activity />
      </OperationsProvider>,
    );
    expect(await screen.findByText("Complete")).toBeInTheDocument();
  });

  it("does not look up the outcome of a workflow run", async () => {
    let lookups = 0;
    server.use(
      http.get("*/api/v1/operation-runs/:id", () => {
        lookups += 1;
        return new HttpResponse(null, { status: 404 });
      }),
    );
    mockActiveOps = [
      {
        ...runningRow("run-6", "op-6"),
        workflow: { workflow_id: "w", name: "Mix", run_number: 1 },
      },
    ];
    const { rerender } = renderWithProviders(
      <OperationsProvider>{null}</OperationsProvider>,
    );
    mockActiveOps = [];
    rerender(<OperationsProvider>{null}</OperationsProvider>);

    await new Promise((r) => setTimeout(r, 20));
    expect(lookups).toBe(0);
  });
});
