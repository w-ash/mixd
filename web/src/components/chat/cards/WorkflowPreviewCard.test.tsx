import { fireEvent, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { type SaveProposal, useChatStore } from "#/stores/chat-store";
import { server } from "#/test/setup";
import { renderWithProviders } from "#/test/test-utils";

import { WorkflowPreviewCard } from "./WorkflowPreviewCard";
import {
  type GenerateWorkflowResult,
  isGenerateWorkflowResult,
} from "./workflow-preview-types";

// WorkflowGraph runs React Flow + an async ELK layout that jsdom cannot render
// (WorkflowGraph.test.tsx covers it). The stub shows the task count it receives.
vi.mock("#/components/shared/WorkflowGraph", () => ({
  WorkflowGraph: ({ tasks }: { tasks: unknown[] }) => (
    <div data-testid="workflow-graph">{tasks.length} tasks</div>
  ),
}));

const RESULT: GenerateWorkflowResult = {
  status: "valid",
  workflow_def: {
    id: "chill-weekend",
    name: "Chill Weekend",
    description: "Liked tracks you haven't played lately.",
    version: "1.0",
    tasks: [
      { id: "src", type: "source.preferred_tracks", config: {}, upstream: [] },
      {
        id: "dest",
        type: "destination.create_playlist",
        config: { name: "Chill Weekend" },
        upstream: ["src"],
      },
    ],
  },
  warnings: [],
  task_count: 2,
};

function resetStore() {
  useChatStore.setState({
    messages: [],
    confirmationStates: {},
  });
}

beforeEach(resetStore);

describe("WorkflowPreviewCard", () => {
  it("names the draft and its steps, with the graph one click away", async () => {
    renderWithProviders(
      <WorkflowPreviewCard toolCallId="g1" result={RESULT} />,
    );

    expect(screen.getByText("Chill Weekend")).toBeInTheDocument();
    expect(screen.getByText("2 nodes")).toBeInTheDocument();
    expect(
      screen.getAllByRole("listitem").map((step) => step.textContent),
    ).toEqual(["Source", "Destination"]);
    expect(screen.queryByTestId("workflow-graph")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "View graph" }));
    expect(await screen.findByTestId("workflow-graph")).toHaveTextContent(
      "2 tasks",
    );
  });

  it("Save confirms the sibling proposal and the label reflects create mode", () => {
    const onConfirm = vi.fn();
    renderWithProviders(
      <WorkflowPreviewCard
        toolCallId="g1"
        result={RESULT}
        saveProposal={{ actionId: "a1", mode: "create" }}
        onConfirm={onConfirm}
      />,
    );

    const save = screen.getByRole("button", { name: "Save workflow" });
    fireEvent.click(save);
    expect(onConfirm).toHaveBeenCalledWith("a1");
  });

  it("shows what the save changes and warns before the user can confirm", () => {
    const proposal: SaveProposal = {
      actionId: "a1",
      mode: "update",
      changes: ["1 step changed", "From now on it makes a public playlist"],
      warning:
        "This workflow makes a public playlist on Apple Music. Others can see your name.",
    };
    renderWithProviders(
      <WorkflowPreviewCard
        toolCallId="g1"
        result={RESULT}
        saveProposal={proposal}
        onConfirm={vi.fn()}
      />,
    );

    const warning = screen.getByRole("alert");
    expect(warning).toHaveTextContent("makes a public playlist on Apple Music");
    expect(
      screen.getByText("From now on it makes a public playlist"),
    ).toBeInTheDocument();
    expect(
      warning.compareDocumentPosition(
        screen.getByRole("button", { name: "Save changes" }),
      ) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("warns for a proposal that came in a later message", () => {
    useChatStore.setState({
      messages: [
        {
          id: "m1",
          role: "assistant",
          content: "",
          toolCalls: [
            { id: "g1", name: "generate_workflow_def", result: RESULT },
          ],
        },
        {
          id: "m2",
          role: "assistant",
          content: "",
          toolCalls: [
            {
              id: "s1",
              name: "save_workflow",
              result: {
                status: "pending_confirmation",
                action_id: "a1",
                details: {
                  mode: "create",
                  changes: ["It has 2 steps"],
                  warning: "This workflow makes a public playlist on Spotify.",
                },
              },
            },
          ],
        },
      ],
    } as never);
    renderWithProviders(
      <WorkflowPreviewCard
        toolCallId="g1"
        result={RESULT}
        onConfirm={vi.fn()}
      />,
    );

    expect(screen.getByRole("alert")).toHaveTextContent(
      "This workflow makes a public playlist on Spotify.",
    );
    expect(screen.getByText("It has 2 steps")).toBeInTheDocument();
  });

  it("label flips to Save changes for update proposals", () => {
    renderWithProviders(
      <WorkflowPreviewCard
        toolCallId="g1"
        result={RESULT}
        saveProposal={{ actionId: "a1", mode: "update" }}
        onConfirm={vi.fn()}
      />,
    );

    expect(
      screen.getByRole("button", { name: "Save changes" }),
    ).toBeInTheDocument();
  });

  it("falls back to a synthetic message when no proposal exists", () => {
    const onSendMessage = vi.fn();
    renderWithProviders(
      <WorkflowPreviewCard
        toolCallId="g1"
        result={RESULT}
        onSendMessage={onSendMessage}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Save workflow" }));
    expect(onSendMessage).toHaveBeenCalledWith("Save this workflow.");
  });

  it("Discard cancels the proposal", () => {
    const onCancel = vi.fn();
    renderWithProviders(
      <WorkflowPreviewCard
        toolCallId="g1"
        result={RESULT}
        saveProposal={{ actionId: "a1", mode: "create" }}
        onConfirm={vi.fn()}
        onCancel={onCancel}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(onCancel).toHaveBeenCalledWith("a1");
  });

  it("collapses when a newer generate call exists in the conversation", () => {
    useChatStore.setState({
      messages: [
        {
          id: "m2",
          role: "assistant",
          content: "",
          toolCalls: [
            { id: "g2", name: "generate_workflow_def", kind: "read" },
          ],
        },
      ],
    });

    renderWithProviders(
      <WorkflowPreviewCard toolCallId="g1" result={RESULT} />,
    );

    expect(screen.getByText(/replaced by a newer draft/i)).toBeInTheDocument();
    expect(screen.queryByText("Chill Weekend")).not.toBeInTheDocument();
  });

  it("shows the saved state and workflows link once confirmed", () => {
    useChatStore.setState({ confirmationStates: { a1: "confirmed" } });

    renderWithProviders(
      <WorkflowPreviewCard
        toolCallId="g1"
        result={RESULT}
        saveProposal={{ actionId: "a1", mode: "create" }}
        onConfirm={vi.fn()}
      />,
    );

    expect(screen.getByText("Saved")).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: /open in workflows/i }),
    ).toHaveAttribute("href", "/workflows");
    expect(
      screen.queryByRole("button", { name: "Save workflow" }),
    ).not.toBeInTheDocument();
  });

  it("renders validation warnings", () => {
    renderWithProviders(
      <WorkflowPreviewCard
        toolCallId="g1"
        result={{
          ...RESULT,
          warnings: [
            { task_id: "flt", field: "config", message: "needs an enricher" },
          ],
        }}
      />,
    );

    expect(screen.getByText(/needs an enricher/)).toBeInTheDocument();
  });
});

describe("feedback thumbs", () => {
  it("thumbs-up posts feedback with the triggering prompt", async () => {
    useChatStore.setState({
      messages: [
        { id: "u1", role: "user", content: "build me a chill mix" },
        { id: "a1", role: "assistant", content: "" },
      ],
    });
    let received: Record<string, unknown> | null = null;
    server.use(
      http.post("*/api/v1/chat/feedback", async ({ request }) => {
        received = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ id: "f1" }, { status: 201 });
      }),
    );

    renderWithProviders(
      <WorkflowPreviewCard toolCallId="g1" messageId="a1" result={RESULT} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Good draft" }));

    await waitFor(() => expect(received).not.toBeNull());
    expect(received).toMatchObject({
      prompt: "build me a chill mix",
      signal: "positive",
      note: null,
    });
    // The thanks message is driven by the mutation's success state (F5), which
    // settles a tick after the request is received.
    await waitFor(() =>
      expect(screen.getByText(/thanks for the feedback/i)).toBeInTheDocument(),
    );
  });

  it("re-enables the thumbs and shows an error when feedback fails", async () => {
    server.use(
      http.post("*/api/v1/chat/feedback", () =>
        HttpResponse.json({ error: "nope" }, { status: 500 }),
      ),
    );

    renderWithProviders(
      <WorkflowPreviewCard toolCallId="g1" result={RESULT} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Good draft" }));

    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent(/couldn't send/i),
    );
    // Buttons come back so the user can retry rather than being stuck.
    expect(screen.getByRole("button", { name: "Good draft" })).toBeEnabled();
  });

  it("thumbs-down opens a note field and sends it", async () => {
    let received: Record<string, unknown> | null = null;
    server.use(
      http.post("*/api/v1/chat/feedback", async ({ request }) => {
        received = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ id: "f1" }, { status: 201 });
      }),
    );

    renderWithProviders(
      <WorkflowPreviewCard toolCallId="g1" result={RESULT} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Poor draft" }));
    fireEvent.change(screen.getByLabelText("Feedback note"), {
      target: { value: "wrong genre entirely" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Send feedback" }));

    await waitFor(() => expect(received).not.toBeNull());
    expect(received).toMatchObject({
      signal: "negative",
      note: "wrong genre entirely",
    });
  });
});

describe("isGenerateWorkflowResult", () => {
  it("accepts the dispatcher payload and rejects near-misses", () => {
    expect(isGenerateWorkflowResult(RESULT)).toBe(true);
    expect(isGenerateWorkflowResult({ status: "valid" })).toBe(false);
    expect(isGenerateWorkflowResult(null)).toBe(false);
    expect(
      isGenerateWorkflowResult({
        status: "valid",
        workflow_def: { name: "x", tasks: [{ id: 1 }] },
      }),
    ).toBe(false);
  });
});
