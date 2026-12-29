import { HttpResponse, http } from "msw";
import { Route, Routes, useParams } from "react-router";
import { describe, expect, it } from "vitest";

import type { WorkflowSummarySchema } from "#/api/generated/model";
import { BackLink } from "#/components/shared/BackLink";
import { Toaster } from "#/components/ui/sonner";
import { Table, TableBody } from "#/components/ui/table";
import { server } from "#/test/setup";
import { renderWithProviders, screen, userEvent } from "#/test/test-utils";

import { WorkflowRow } from "./WorkflowRow";

const wf: WorkflowSummarySchema = {
  id: "11111111-1111-1111-1111-111111111111",
  name: "Flow A",
  description: "A pipeline",
  definition_version: 1,
  task_count: 3,
  node_types: ["source.preferred_tracks"],
  updated_at: "2026-05-30T00:00:00Z",
};

const NONE: ReadonlySet<string> = new Set<string>();

describe("WorkflowRow", () => {
  it.each([
    ["card", (row: React.ReactElement) => row],
    [
      "table",
      (row: React.ReactElement) => (
        <Table>
          <TableBody>{row}</TableBody>
        </Table>
      ),
    ],
  ] as const)(
    "renders the title link and Edit, Duplicate, Run actions in the %s variant",
    (variant, wrap) => {
      renderWithProviders(
        wrap(
          <WorkflowRow
            wf={wf}
            runningWorkflowIds={NONE}
            localRunWorkflowId={null}
            variant={variant}
          />,
        ),
      );

      expect(screen.getByRole("link", { name: "Flow A" })).toHaveAttribute(
        "href",
        `/workflows/${wf.id}`,
      );
      expect(screen.getByLabelText("Edit workflow")).toBeInTheDocument();
      expect(screen.getByLabelText("Duplicate workflow")).toBeInTheDocument();
      expect(screen.getByLabelText("Run workflow")).toBeInTheDocument();
    },
  );

  it("gives the workflow's page the way back to the same list page", async () => {
    renderWithProviders(
      <Routes>
        <Route
          path="/workflows"
          element={
            <WorkflowRow
              wf={wf}
              runningWorkflowIds={NONE}
              localRunWorkflowId={null}
              variant="card"
            />
          }
        />
        <Route
          path="/workflows/:id"
          element={<BackLink to="/workflows">Workflows</BackLink>}
        />
      </Routes>,
      { routerProps: { initialEntries: ["/workflows?page=2"] } },
    );

    await userEvent.click(screen.getByRole("link", { name: "Flow A" }));

    expect(screen.getByRole("link", { name: "Workflows" })).toHaveAttribute(
      "href",
      "/workflows?page=2",
    );
  });

  it("links the Edit action to the workflow editor", () => {
    renderWithProviders(
      <WorkflowRow
        wf={wf}
        runningWorkflowIds={NONE}
        localRunWorkflowId={null}
        variant="card"
      />,
    );

    expect(screen.getByLabelText("Edit workflow").closest("a")).toHaveAttribute(
      "href",
      `/workflows/${wf.id}/edit`,
    );
  });

  describe("Duplicate", () => {
    function EditorPage() {
      return <h1>Editing {useParams().id}</h1>;
    }

    const duplicate = async (answer: () => Response) => {
      server.use(http.post(`*/api/v1/workflows/${wf.id}/duplicate`, answer));
      renderWithProviders(
        <>
          <Routes>
            <Route
              path="/workflows"
              element={
                <WorkflowRow
                  wf={wf}
                  runningWorkflowIds={NONE}
                  localRunWorkflowId={null}
                  variant="card"
                />
              }
            />
            <Route path="/workflows/:id/edit" element={<EditorPage />} />
          </Routes>
          <Toaster />
        </>,
        { routerProps: { initialEntries: ["/workflows"] } },
      );
      await userEvent.click(screen.getByLabelText("Duplicate workflow"));
    };

    it("opens the copy in the editor", async () => {
      await duplicate(() =>
        HttpResponse.json({ ...wf, id: "the-copy" }, { status: 201 }),
      );

      expect(
        await screen.findByRole("heading", { name: "Editing the-copy" }),
      ).toBeInTheDocument();
      expect(await screen.findByText("Workflow duplicated")).toBeVisible();
    });

    it("stays on the list and says so when it fails", async () => {
      await duplicate(() =>
        HttpResponse.json(
          { error: { code: "NOT_FOUND", message: "No such workflow" } },
          { status: 404 },
        ),
      );

      expect(
        await screen.findByText("Failed to duplicate workflow"),
      ).toBeVisible();
      expect(screen.getByRole("link", { name: "Flow A" })).toBeInTheDocument();
    });
  });

  it("shows a failing marker only when the schedule is in a failed streak", () => {
    const { rerender } = renderWithProviders(
      <WorkflowRow
        wf={wf}
        runningWorkflowIds={NONE}
        localRunWorkflowId={null}
        variant="card"
      />,
    );
    expect(screen.queryByText("Failing")).not.toBeInTheDocument();

    rerender(
      <WorkflowRow
        wf={wf}
        runningWorkflowIds={NONE}
        localRunWorkflowId={null}
        variant="card"
        scheduleFailing
      />,
    );
    expect(screen.getByText("Failing")).toBeInTheDocument();
  });

  describe("successful run count", () => {
    it("renders the count in the table variant", () => {
      renderWithProviders(
        <Table>
          <TableBody>
            <WorkflowRow
              wf={{ ...wf, successful_run_count: 24 }}
              runningWorkflowIds={NONE}
              localRunWorkflowId={null}
              variant="table"
            />
          </TableBody>
        </Table>,
      );

      expect(screen.getByTitle("24 successful runs")).toHaveTextContent("24");
    });

    it("renders an em-dash rather than a zero for a never-succeeded workflow", () => {
      renderWithProviders(
        <Table>
          <TableBody>
            <WorkflowRow
              wf={{ ...wf, successful_run_count: 0 }}
              runningWorkflowIds={NONE}
              localRunWorkflowId={null}
              variant="table"
            />
          </TableBody>
        </Table>,
      );

      expect(screen.getByTitle("0 successful runs")).toHaveTextContent("—");
    });

    it("singularises a single run in the card variant", () => {
      renderWithProviders(
        <WorkflowRow
          wf={{ ...wf, successful_run_count: 1 }}
          runningWorkflowIds={NONE}
          localRunWorkflowId={null}
          variant="card"
        />,
      );

      expect(screen.getByText("1 run")).toBeInTheDocument();
    });
  });

  describe("running state", () => {
    const RUNNING: ReadonlySet<string> = new Set([wf.id]);

    it("shows Running for a run this tab never started", () => {
      // The scheduler/cross-tab case: no local execution state at all, but the
      // server says this workflow is in flight.
      renderWithProviders(
        <Table>
          <TableBody>
            <WorkflowRow
              wf={{ ...wf, last_run: undefined }}
              runningWorkflowIds={RUNNING}
              localRunWorkflowId={null}
              variant="table"
            />
          </TableBody>
        </Table>,
      );

      expect(screen.getByText("Running")).toBeInTheDocument();
      expect(screen.getByLabelText("Workflow is running")).toHaveAttribute(
        "aria-disabled",
        "true",
      );
    });

    it("prefers the live state over a stale completed last_run", () => {
      renderWithProviders(
        <Table>
          <TableBody>
            <WorkflowRow
              wf={{
                ...wf,
                last_run: {
                  id: "22222222-2222-2222-2222-222222222222",
                  run_number: 4,
                  status: "completed",
                },
              }}
              runningWorkflowIds={RUNNING}
              localRunWorkflowId={null}
              variant="table"
            />
          </TableBody>
        </Table>,
      );

      expect(screen.getByText("Running")).toBeInTheDocument();
      expect(screen.queryByText("Completed")).not.toBeInTheDocument();
    });

    it("leaves other rows runnable when a different workflow runs server-side", () => {
      // Only the local SSE slot blocks other rows — a server-side run elsewhere
      // does not, because uq_workflow_runs_active is per-workflow.
      renderWithProviders(
        <Table>
          <TableBody>
            <WorkflowRow
              wf={wf}
              runningWorkflowIds={new Set(["some-other-workflow"])}
              localRunWorkflowId={null}
              variant="table"
            />
          </TableBody>
        </Table>,
      );

      expect(screen.getByLabelText("Run workflow")).toBeEnabled();
    });

    it("disables other rows while this tab streams a different workflow", () => {
      renderWithProviders(
        <Table>
          <TableBody>
            <WorkflowRow
              wf={wf}
              runningWorkflowIds={NONE}
              localRunWorkflowId="some-other-workflow"
              variant="table"
            />
          </TableBody>
        </Table>,
      );

      expect(screen.getByLabelText("Run workflow")).toBeDisabled();
    });
  });
});
