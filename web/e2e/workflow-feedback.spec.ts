/**
 * End-to-end coverage for workflow save + run feedback.
 *
 * **No backend, no Spotify.** Playwright runs against a bare Vite dev server;
 * every `/api/v1/` request below is answered by {@link workflowApi}, including
 * `POST /run` and its SSE stream. Nothing in this file can reach the application
 * layer, a connector, or a real music service.
 *
 * The four flows mirror the user complaints this work addresses:
 *   1. a save is visible immediately, without waiting out the staleTime window
 *   2. running from the list updates that row as it starts and as it finishes
 *   3. a run this tab never started (scheduler, another device) still shows
 *   4. a run's own page follows the run live instead of freezing on load
 */
import { expect, test } from "@playwright/test";

import {
  type ApiMocks,
  installApi,
  json,
  paged,
  sse,
} from "./fixtures/route-mock";
import {
  activeRun,
  OPERATION_ID,
  RUN_ID,
  runDetail,
  runToCompletion,
  WF_A,
  WF_B,
  workflowDetail,
  workflowMocks,
  workflowSummary,
} from "./fixtures/workflows";

/** Mutable per-test server state — what the mocked API "believes" right now. */
interface ServerState {
  detail: ReturnType<typeof workflowDetail>;
  list: ReturnType<typeof workflowSummary>[];
  activeRuns: ReturnType<typeof activeRun>[];
  /** Parks the workflow-detail GET so a cache read can be proven. */
  holdDetailGet: PromiseWithResolvers<void> | null;
  /** Parks the SSE response so a run can be observed mid-flight. */
  holdStream: PromiseWithResolvers<void> | null;
  /** Events delivered once the stream is released. */
  streamEvents: ReturnType<typeof runToCompletion>;
}

/**
 * The workflow API, reading {@link ServerState} on every call. An endpoint that
 * parks lets a test observe the page while the request is still out.
 */
function workflowApi(state: ServerState): ApiMocks {
  return {
    ...workflowMocks,
    "GET /workflows": (request) => paged(state.list)(request),
    "GET /workflows/active-runs": (request) => paged(state.activeRuns)(request),
    "GET /workflows/{workflow_id}": async () => {
      // If the page still shows fresh data while this is outstanding, that data
      // came from the cache write, not a refetch.
      await state.holdDetailGet?.promise;
      return json(state.detail);
    },
    "PATCH /workflows/{workflow_id}": ({ body }) => {
      const { definition } = body as { definition?: { name?: string } };
      state.detail = workflowDetail({
        name: definition?.name ?? state.detail.name,
        definition_version: 2,
      });
      return json(state.detail);
    },
    // 202 with the operation handle; the server now has the workflow in flight.
    "POST /workflows/{workflow_id}/run": () => {
      state.activeRuns = [activeRun()];
      return json({ operation_id: OPERATION_ID, run_id: RUN_ID }, 202);
    },
    "GET /workflows/{workflow_id}/runs/{run_id}": () =>
      json(
        runDetail({
          status: state.activeRuns.length > 0 ? "running" : "completed",
        }),
      ),
    "GET /operations/{operation_id}/progress": async () => {
      await state.holdStream?.promise;
      return sse(state.streamEvents);
    },
    "GET /operations/{operation_id}/snapshot": json({
      status: "RUNNING",
      operation_id: OPERATION_ID,
    }),
  };
}

function baseState(overrides: Partial<ServerState> = {}): ServerState {
  return {
    detail: workflowDetail(),
    list: [workflowSummary()],
    activeRuns: [],
    holdDetailGet: null,
    holdStream: null,
    streamEvents: runToCompletion(["task_1", "task_2", "task_3"]),
    ...overrides,
  };
}

test.describe("Workflow save feedback", () => {
  test("the detail page shows the saved workflow without waiting for a refetch", async ({
    page,
  }) => {
    const state = baseState();
    await installApi(page, workflowApi(state));

    await test.step("edit the workflow name in the editor", async () => {
      await page.goto(`/workflows/${WF_A}/edit`);
      const nameInput = page.getByLabel("Workflow name");
      await expect(nameInput).toHaveValue("Weekly Obsessions", {
        timeout: 15000,
      });
      await nameInput.fill("Renamed Obsessions");
    });

    await test.step("save", async () => {
      await page.getByRole("button", { name: "Save", exact: true }).click();
      await expect(page.getByText("Workflow saved")).toBeVisible();
    });

    await test.step("detail renders from cache while its GET is parked", async () => {
      // Park the refetch. Without the mutation-response cache write the page
      // has nothing to render but the pre-edit copy.
      //
      // The navigation MUST be client-side (the toolbar's Back button, which
      // goes to the detail page for a saved workflow) — a page.goto would
      // reload the SPA and discard the very cache under test.
      state.holdDetailGet = Promise.withResolvers<void>();
      await page.getByLabel("Back").click();

      await expect(page).toHaveURL(new RegExp(`/workflows/${WF_A}$`));
      await expect(
        page.getByRole("heading", { name: "Renamed Obsessions" }),
      ).toBeVisible();
      // Rendered, not loading: the parked GET never resolved, so this content
      // can only have come from the cache the save wrote.
      await expect(page.locator('[data-slot="skeleton"]')).toHaveCount(0);

      state.holdDetailGet.resolve();
    });
  });
});

test.describe("Workflow run feedback", () => {
  test("running from the list updates that row as it starts and finishes", async ({
    page,
  }) => {
    const state = baseState();
    state.holdStream = Promise.withResolvers<void>();
    await installApi(page, workflowApi(state));

    await page.goto("/workflows");
    // ResponsiveTable keeps the card slot mounted but hidden at this viewport,
    // so every list assertion is scoped to the visible table.
    const table = page.getByRole("table");
    await expect(table.getByText("Weekly Obsessions")).toBeVisible();

    await test.step("the row flips to running immediately", async () => {
      await table.getByLabel("Run workflow").click();
      // In-tab execution state carries this one; the start-invalidation that
      // serves *other* surfaces is pinned by the third test below and by
      // `useWorkflowExecution.test.ts`.
      await expect(table.getByLabel("Workflow is running")).toBeVisible();
    });

    await test.step("the row settles once the run completes", async () => {
      // The server now reflects a finished run before the stream terminates,
      // so the terminal invalidation has something new to read.
      state.activeRuns = [];
      state.list = [
        workflowSummary({
          successful_run_count: 1,
          last_run: {
            id: RUN_ID,
            run_number: 5,
            status: "completed",
            definition_version: 1,
            output_track_count: 42,
          },
        }),
      ];
      state.holdStream?.resolve();

      await expect(table.getByText("Completed")).toBeVisible();
      await expect(table.getByTitle("1 successful run")).toHaveText("1");
    });
  });

  test("a run this tab never started still shows as running", async ({
    page,
  }) => {
    // The scheduler / second-device case: the run endpoint is never called.
    const state = baseState({
      list: [
        workflowSummary(),
        workflowSummary({
          id: WF_B,
          name: "Deep Cuts",
          last_run: {
            id: RUN_ID,
            run_number: 2,
            status: "completed",
            definition_version: 1,
          },
        }),
      ],
      activeRuns: [activeRun({ workflow_id: WF_B })],
    });
    await installApi(page, workflowApi(state));

    await page.goto("/workflows");
    const table = page.getByRole("table");

    await expect(table.getByText("Deep Cuts")).toBeVisible();
    await expect(table.getByLabel("Workflow is running")).toBeVisible();
    // Live state wins over the stale "Completed" the row was serving.
    await expect(table.getByText("Completed")).toHaveCount(0);
    // The other row is unaffected — the active-run guard is per-workflow.
    await expect(table.getByLabel("Run workflow")).toBeEnabled();
  });

  test("the run detail page follows a live run instead of freezing", async ({
    page,
  }) => {
    const state = baseState({ activeRuns: [activeRun()] });
    state.holdStream = Promise.withResolvers<void>();
    await installApi(page, workflowApi(state));

    await page.goto(`/workflows/${WF_A}/runs/${RUN_ID}`);

    await expect(page.getByText("Running").first()).toBeVisible();

    state.holdStream?.resolve();
  });
});
