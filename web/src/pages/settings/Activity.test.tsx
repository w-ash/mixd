import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";

import type {
  OperationRunDetailSchema,
  OperationRunListResponse,
  OperationRunSummarySchema,
} from "#/api/generated/model";
import { server } from "#/test/setup";
import {
  renderWithProviders,
  screen,
  userEvent,
  waitFor,
  within,
} from "#/test/test-utils";

// The transport, not the hook: jsdom has no event stream to read.
vi.mock("#/api/sse-client", () => ({ connectToSSE: vi.fn() }));

import { connectToSSE } from "#/api/sse-client";

import { Activity } from "./Activity";

function makeSummary(
  overrides: Partial<OperationRunSummarySchema> = {},
): OperationRunSummarySchema {
  return {
    id: "00000000-0000-0000-0000-000000000001",
    operation_id: null,
    operation_type: "import_lastfm_history",
    started_at: "2026-04-26T10:00:00Z",
    ended_at: "2026-04-26T10:01:00Z",
    status: "complete",
    counts: { tracks: 100 },
    issue_count: 0,
    retryable: false,
    initiated_by: "manual",
    touched: [],
    ...overrides,
  };
}

function setupListMock(rows: OperationRunSummarySchema[]) {
  const response: OperationRunListResponse = {
    data: rows,
    limit: 20,
    next_cursor: null,
  };
  server.use(
    http.get("*/api/v1/operation-runs", () => HttpResponse.json(response)),
  );
}

function setupDetailMock(detail: OperationRunDetailSchema) {
  server.use(
    http.get("*/api/v1/operation-runs/:id", () => HttpResponse.json(detail)),
  );
}

describe("Activity", () => {
  it("shows the empty state when there are no runs", async () => {
    setupListMock([]);
    renderWithProviders(<Activity />);

    expect(await screen.findByText(/No activity yet/i)).toBeInTheDocument();
  });

  it("lists each run with its operation label, status and issue count", async () => {
    setupListMock([
      makeSummary({
        id: "00000000-0000-0000-0000-000000000001",
        operation_type: "import_spotify_likes",
        status: "complete",
      }),
      makeSummary({
        id: "00000000-0000-0000-0000-000000000002",
        operation_type: "import_spotify_history",
        status: "partial",
        counts: { track_plays: 98, errors: 2 },
        issue_count: 3,
      }),
      makeSummary({
        id: "00000000-0000-0000-0000-000000000003",
        operation_type: "apply_assignments_bulk",
        status: "error",
      }),
    ]);
    renderWithProviders(<Activity />);

    const rows = await screen.findAllByRole("button", { expanded: false });
    expect(rows.map((row) => row.textContent)).toEqual([
      expect.stringContaining("Spotify likes import"),
      expect.stringContaining("Spotify history import"),
      expect.stringContaining("Apply all assignments"),
    ]);
    // A partial run is told apart from both a clean and a failed one.
    expect(within(rows[0]).getByText("Complete")).toBeInTheDocument();
    expect(
      within(rows[1]).getByText("Completed with issues"),
    ).toBeInTheDocument();
    expect(within(rows[1]).getByText("3 issues")).toBeInTheDocument();
    expect(within(rows[2]).getByText("Error")).toBeInTheDocument();
    // Only a run with issues shows a count.
    expect(within(rows[0]).queryByText(/issue/)).not.toBeInTheDocument();
  });

  it("lists the exact unresolved tracks as legible rows, not JSON blobs", async () => {
    // The point of the feature: "which tracks couldn't be imported?" is
    // answerable from the row, not only from the server logs — and answerable at
    // a glance, which a stringified payload per track is not.
    const targetId = "00000000-0000-0000-0000-000000000077";
    setupListMock([
      makeSummary({ id: targetId, status: "partial", issue_count: 3 }),
    ]);
    setupDetailMock({
      id: targetId,
      operation_id: null,
      touched: [],
      operation_type: "import_spotify_history",
      started_at: "2026-04-26T10:00:00Z",
      ended_at: "2026-04-26T10:01:00Z",
      status: "partial",
      counts: { track_plays: 98, errors: 2 },
      issues: [
        { message: "2 of 100 plays failed import" },
        {
          track: "Aphex Twin - Xtal",
          spotify_id: "abc",
          reason: "track_resolution_failed",
        },
        {
          track: "Boards of Canada - Roygbiv",
          spotify_id: "def",
          reason: "track_resolution_failed",
        },
      ],
      retryable: false,
      initiated_by: "manual",
    });

    const { container } = renderWithProviders(<Activity />, {
      routerProps: { initialEntries: [`/settings/activity?run=${targetId}`] },
    });

    await waitFor(() => {
      expect(screen.getByText("Aphex Twin - Xtal")).toBeInTheDocument();
    });
    expect(screen.getByText("Boards of Canada - Roygbiv")).toBeInTheDocument();
    // The reason stays visible — it's what distinguishes "no match found" from
    // "the API refused the call".
    expect(screen.getAllByText("track_resolution_failed")).toHaveLength(2);
    // The headline message is prose, not a one-key object.
    expect(
      screen.getByText("2 of 100 plays failed import"),
    ).toBeInTheDocument();
    // Legibility, not just presence: no raw JSON punctuation for known shapes.
    expect(container.textContent).not.toContain('"track":');
    expect(container.textContent).not.toContain('"message":');
    expect(container.textContent).not.toContain('"spotify_id":');
  });

  it("shows the Assistant badge only for an assistant-initiated run", async () => {
    setupListMock([
      makeSummary({
        id: "00000000-0000-0000-0000-000000000001",
        operation_type: "import_spotify_likes",
        initiated_by: "assistant",
      }),
      makeSummary({
        id: "00000000-0000-0000-0000-000000000002",
        operation_type: "apply_assignments_bulk",
        initiated_by: "manual",
      }),
    ]);
    renderWithProviders(<Activity />);

    // Exactly one Assistant badge — the manual run does not get one.
    await screen.findByText("Spotify likes import");
    expect(screen.getAllByText("Assistant")).toHaveLength(1);
  });

  it("names the album or the artist that an enrichment could not process", async () => {
    const targetId = "00000000-0000-0000-0000-000000000078";
    setupListMock([makeSummary({ id: targetId, issue_count: 2 })]);
    setupDetailMock({
      ...makeSummary({ id: targetId, operation_type: "album_enrichment" }),
      issues: [
        {
          album: "500 albums",
          reason: "MusicBrainz answered for none of them",
        },
        { artist: "Justice", reason: "ServiceUnavailableError" },
      ],
    });
    renderWithProviders(<Activity />, {
      routerProps: { initialEntries: [`/settings/activity?run=${targetId}`] },
    });

    expect(await screen.findByText("500 albums")).toBeInTheDocument();
    expect(
      screen.getByText("MusicBrainz answered for none of them"),
    ).toBeInTheDocument();
    expect(screen.getByText("Justice")).toBeInTheDocument();
  });

  it("puts a linked run on top when it is older than the first page", async () => {
    const linked = "00000000-0000-0000-0000-000000000079";
    setupListMock([makeSummary({ operation_type: "import_spotify_likes" })]);
    setupDetailMock({
      ...makeSummary({
        id: linked,
        operation_type: "album_enrichment",
        status: "running",
        ended_at: null,
      }),
      issues: [],
    });
    renderWithProviders(<Activity />, {
      routerProps: { initialEntries: [`/settings/activity?run=${linked}`] },
    });

    expect(
      await screen.findByRole("button", {
        name: /Album enrichment/,
        expanded: true,
      }),
    ).toBeInTheDocument();
    const rows = screen.getAllByRole("listitem");
    expect(rows[0]).toHaveTextContent("Album enrichment");
    expect(rows).toHaveLength(2);

    // Closing the row leaves it in place, so that it can be opened again.
    await userEvent.click(
      screen.getByRole("button", { name: /Album enrichment/ }),
    );
    expect(
      await screen.findByRole("button", {
        name: /Album enrichment/,
        expanded: false,
      }),
    ).toBeInTheDocument();
  });

  it("auto-expands ?run=<id>, and falls back to JSON for an unknown issue shape", async () => {
    const targetId = "00000000-0000-0000-0000-000000000042";
    setupListMock([makeSummary({ id: targetId, issue_count: 1 })]);
    setupDetailMock({
      id: targetId,
      operation_id: null,
      touched: [],
      operation_type: "import_lastfm_history",
      started_at: "2026-04-26T10:00:00Z",
      ended_at: "2026-04-26T10:01:00Z",
      status: "complete",
      counts: { tracks: 100 },
      issues: [{ track_id: "abc", reason: "no_match" }],
      retryable: false,
      initiated_by: "manual",
    });

    const { container } = renderWithProviders(<Activity />, {
      routerProps: { initialEntries: [`/settings/activity?run=${targetId}`] },
    });

    // Expanded row fires the detail fetch and renders the issue payload. This
    // one is `{track_id, reason}` — not a shape the list knows — so the raw JSON
    // survives rather than the payload vanishing.
    await waitFor(() => {
      expect(screen.getByText(/no_match/)).toBeInTheDocument();
    });
    expect(container.textContent).toContain('"track_id"');
  });

  it("shows the live progress of a running operation, and settles its row", async () => {
    const running = makeSummary({
      operation_id: "op-1",
      operation_type: "album_enrichment",
      status: "running",
      ended_at: null,
    });
    setupListMock([running]);
    const finish = Promise.withResolvers<void>();
    vi.mocked(connectToSSE).mockImplementation(async (url) => {
      expect(url).toContain("/operations/op-1/progress");
      return (async function* () {
        yield {
          event: "progress",
          id: "evt_1",
          data: JSON.stringify({
            current: 120,
            total: 500,
            message: "Resolving releases",
          }),
        };
        await finish.promise;
        yield {
          event: "complete",
          id: "evt_2",
          data: JSON.stringify({ counts: {}, touched: ["operation-runs"] }),
        };
      })();
    });

    renderWithProviders(<Activity />);

    expect(await screen.findByText("Resolving releases")).toBeInTheDocument();
    expect(screen.getByText("120/500")).toBeInTheDocument();

    setupListMock([{ ...running, status: "complete" }]);
    finish.resolve();

    const row = screen.getByRole("button", { name: /Album enrichment/ });
    expect(await within(row).findByText("Complete")).toBeInTheDocument();
    expect(screen.queryByText("120/500")).not.toBeInTheDocument();
  });

  it("adds older runs below the ones on screen", async () => {
    server.use(
      http.get("*/api/v1/operation-runs", ({ request }) => {
        const older = new URL(request.url).searchParams.get("cursor") === "c1";
        return HttpResponse.json({
          data: [
            older
              ? makeSummary({
                  id: "00000000-0000-0000-0000-000000000002",
                  operation_type: "import_spotify_likes",
                })
              : makeSummary(),
          ],
          limit: 20,
          next_cursor: older ? null : "c1",
        });
      }),
    );
    renderWithProviders(<Activity />);

    await userEvent.click(
      await screen.findByRole("button", { name: "Load more" }),
    );

    expect(await screen.findByText("Spotify likes import")).toBeInTheDocument();
    expect(screen.getByText("Last.fm history import")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Load more" }),
    ).not.toBeInTheDocument();
  });

  it("asks the server for one type, from the URL and from the menu", async () => {
    server.use(
      http.get("*/api/v1/operation-runs", ({ request }) => {
        const type = new URL(request.url).searchParams.get("type");
        return HttpResponse.json({
          data:
            type === "likes"
              ? [makeSummary({ operation_type: "import_spotify_likes" })]
              : type === null
                ? [makeSummary()]
                : [],
          limit: 20,
          next_cursor: null,
        });
      }),
    );
    renderWithProviders(<Activity />, {
      routerProps: { initialEntries: ["/settings/activity?type=enrichment"] },
    });

    expect(
      await screen.findByText("No activity of this type"),
    ).toBeInTheDocument();

    await userEvent.click(
      screen.getByRole("combobox", { name: "Filter by type" }),
    );
    await userEvent.click(await screen.findByRole("option", { name: "Likes" }));
    expect(await screen.findByText("Spotify likes import")).toBeInTheDocument();

    await userEvent.click(
      screen.getByRole("combobox", { name: "Filter by type" }),
    );
    await userEvent.click(
      await screen.findByRole("option", { name: "All types" }),
    );
    expect(
      await screen.findByText("Last.fm history import"),
    ).toBeInTheDocument();
  });

  it("leads from a workflow run to the run's own page", async () => {
    setupListMock([
      makeSummary({
        id: "run-9",
        operation_type: "workflow_run",
        workflow: {
          workflow_id: "wf-1",
          name: "Morning mix",
          run_number: 9,
        },
      }),
    ]);
    renderWithProviders(<Activity />);

    expect(
      await screen.findByRole("link", { name: /Morning mix · Run #9/ }),
    ).toHaveAttribute("href", "/workflows/wf-1/runs/run-9");
  });
});
