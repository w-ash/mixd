import { beforeEach, describe, expect, it, vi } from "vitest";

import { type ConfirmationState, useChatStore } from "#/stores/chat-store";
import { renderWithProviders, screen, userEvent } from "#/test/test-utils";

import { ConfirmationCard } from "./ConfirmationCard";

const BASE_PROPS = {
  actionId: "abc-123",
  description: 'Create playlist "Friday Mix" with 24 tracks',
  details: {
    name: "Friday Mix",
    track_count: 24,
    source: "liked tracks",
  },
  confirmLabel: "Create playlist",
  toolName: "create_playlist",
  onConfirm: vi.fn(),
  onCancel: vi.fn(),
};

/** Render the card with its store-owned confirmation state pre-seeded. */
function renderCard(
  props: React.ComponentProps<typeof ConfirmationCard> = BASE_PROPS,
  state: ConfirmationState = "pending",
) {
  useChatStore.setState({ confirmationStates: { [props.actionId]: state } });
  return renderWithProviders(<ConfirmationCard {...props} />);
}

beforeEach(() => {
  useChatStore.setState({ confirmationStates: {}, messages: [] });
});

describe("ConfirmationCard", () => {
  it("renders the description and enabled buttons in the pending state", () => {
    renderCard();
    expect(screen.getByText(BASE_PROPS.description)).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Create playlist" }),
    ).toBeEnabled();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeEnabled();
  });

  it("renders the proposal details through the generic card", () => {
    renderCard();
    expect(screen.getByText("track count")).toBeInTheDocument();
    expect(screen.getByText("24")).toBeInTheDocument();
  });

  it("renders standard `changes` lines as a list when present", () => {
    renderCard({
      ...BASE_PROPS,
      details: {
        operation: "rename",
        changes: ["Rename tag 'chill' → 'mellow'", "Affects 42 tracks"],
        tag_id: "tag-9",
      },
    });
    expect(
      screen.getByText("Rename tag 'chill' → 'mellow'"),
    ).toBeInTheDocument();
    expect(screen.getByText("Affects 42 tracks")).toBeInTheDocument();
    // Raw commit params are not dumped when `changes` drives the display.
    expect(screen.queryByText("tag id")).not.toBeInTheDocument();
    expect(screen.queryByText("tag-9")).not.toBeInTheDocument();
  });

  it("renders the warning banner distinctly for destructive severity", () => {
    renderCard({
      ...BASE_PROPS,
      details: {
        operation: "delete",
        severity: "destructive",
        warning: "This permanently deletes the tag and cannot be undone.",
        changes: ["Delete tag 'archive'", "Affects 8 tracks"],
        tag_id: "tag-3",
      },
    });
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent(
      "This permanently deletes the tag and cannot be undone.",
    );
    // Changes still render alongside the warning.
    expect(screen.getByText("Delete tag 'archive'")).toBeInTheDocument();
  });

  it("shows a warning that is not destructive", () => {
    // A `warning` without `severity: "destructive"` still surfaces — e.g. the
    // delete-link / delete-assignment dispatchers attach a soft caveat. It must
    // reach the user, just without the red destructive treatment.
    renderCard({
      ...BASE_PROPS,
      details: {
        operation: "delete",
        changes: ["Delete sync link link-7"],
        warning:
          "removes the sync link; the playlist and connector data stay intact",
      },
    });
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent(
      "removes the sync link; the playlist and connector data stay intact",
    );
  });

  it("does not render a warning banner when no warning is present", () => {
    // BASE_PROPS.details carries no `warning` key.
    renderCard();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("falls back to the generic display when `changes` is absent", () => {
    // BASE_PROPS.details has no `changes` key.
    renderCard();
    expect(screen.getByText("track count")).toBeInTheDocument();
    expect(screen.getByText("Friday Mix")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("calls onConfirm with the actionId when the approve button is clicked", async () => {
    const onConfirm = vi.fn();
    renderCard({ ...BASE_PROPS, onConfirm });
    await userEvent.click(
      screen.getByRole("button", { name: "Create playlist" }),
    );
    expect(onConfirm).toHaveBeenCalledWith("abc-123");
  });

  it("calls onCancel with the actionId when Cancel is clicked", async () => {
    const onCancel = vi.fn();
    renderCard({ ...BASE_PROPS, onCancel });
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onCancel).toHaveBeenCalledWith("abc-123");
  });

  it("waits while another reply is streaming, when a click would do nothing", () => {
    useChatStore.setState({
      messages: [
        { id: "m1", role: "assistant", content: "Hm", isStreaming: true },
      ],
    });
    renderCard();
    expect(
      screen.getByRole("button", { name: "Create playlist" }),
    ).toBeDisabled();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
  });

  it("drops the warning and the buttons once the action is settled", () => {
    renderCard(
      { ...BASE_PROPS, details: { warning: "This cannot be undone." } },
      "cancelled",
    );
    expect(screen.getByText("Cancelled")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it.each([
    ["manage_playlist", "your playlists", "/playlists"],
    ["import_data", "your import history", "/settings/imports"],
    // A tool with no place of its own.
    ["merge_tracks", "your library", "/library"],
  ])("sends the user to where the effect of %s shows", (toolName, name, to) => {
    renderCard({ ...BASE_PROPS, toolName }, "unanswered");
    expect(screen.getByRole("link", { name })).toHaveAttribute("href", to);
  });
});
