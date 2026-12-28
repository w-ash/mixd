import { act, fireEvent } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { type ChatSSECallbacks, sendChatMessage } from "#/api/chat-sse";
import type { ChatMessage } from "#/stores/chat-store";
import { useChatStore } from "#/stores/chat-store";
import { seedQuery, wasInvalidated } from "#/test/query-utils";
import {
  createTestQueryClient,
  renderWithProviders,
  screen,
} from "#/test/test-utils";

import { ChatPanel } from "./ChatPanel";

// sendChatMessage is the SSE network client (a streamed fetch). Mocking it lets
// each test read the request the panel sends and drive the stream callbacks.
vi.mock("#/api/chat-sse", () => ({ sendChatMessage: vi.fn() }));
const mockSend = vi.mocked(sendChatMessage);

/** The callbacks the panel handed to the (mocked) SSE client on the last send. */
function lastCallbacks(): ChatSSECallbacks {
  return mockSend.mock.calls.at(-1)?.[1] as ChatSSECallbacks;
}

function seedMessages(items: Partial<ChatMessage>[]) {
  const messages: ChatMessage[] = items.map((item, i) => ({
    id: `m-${i}`,
    role: "user",
    content: `msg ${i}`,
    ...item,
  }));
  useChatStore.setState({ messages });
}

const FRIDAY = "Build me a Friday-night dinner playlist";

function ask(question: string) {
  const input = screen.getByPlaceholderText(/ask about your music/i);
  fireEvent.change(input, { target: { value: question } });
  fireEvent.keyDown(input, { key: "Enter" });
}

const click = (name: string) =>
  fireEvent.click(screen.getByRole("button", { name }));

function resetStore() {
  useChatStore.setState({
    messages: [],
    abortController: null,
    isPanelOpen: false,
    confirmationStates: {},
  });
}

describe("ChatPanel", () => {
  beforeEach(() => {
    resetStore();
    mockSend.mockReset();
    mockSend.mockResolvedValue(undefined);
  });

  it("sends a suggested question as the user turn and streams the reply", () => {
    renderWithProviders(<ChatPanel />);
    fireEvent.click(
      screen.getByRole("button", { name: /friday-night dinner playlist/i }),
    );

    // The question shows as the user's turn in the conversation.
    expect(
      screen.getByText("Build me a Friday-night dinner playlist"),
    ).toBeInTheDocument();

    expect(mockSend).toHaveBeenCalledTimes(1);
    const [messages, , signal, confirmation, effort] = mockSend.mock.calls[0];
    // Only the user turn goes to the model: the empty assistant placeholder
    // is not sent.
    expect(messages).toEqual([
      { role: "user", content: "Build me a Friday-night dinner playlist" },
    ]);
    // Stop aborts this request through the controller the store holds.
    expect(signal).toBe(useChatStore.getState().abortController?.signal);
    expect(confirmation).toBeUndefined();
    expect(effort).toBe("high"); // "standard" default -> high
  });

  it("passes the current workflow id when the editor route is open", () => {
    renderWithProviders(<ChatPanel />, {
      routerProps: { initialEntries: ["/workflows/abc-123/edit"] },
    });
    fireEvent.click(
      screen.getByRole("button", { name: /friday-night dinner playlist/i }),
    );

    const currentWorkflowId = mockSend.mock.calls.at(-1)?.[5];
    expect(currentWorkflowId).toBe("abc-123");
  });

  it("sends no workflow id outside the editor route", () => {
    renderWithProviders(<ChatPanel />, {
      routerProps: { initialEntries: ["/"] },
    });
    fireEvent.click(
      screen.getByRole("button", { name: /friday-night dinner playlist/i }),
    );

    const currentWorkflowId = mockSend.mock.calls.at(-1)?.[5];
    expect(currentWorkflowId).toBeUndefined();
  });

  it("sends the current UI section for tool routing", () => {
    renderWithProviders(<ChatPanel />, {
      routerProps: { initialEntries: ["/playlists/xyz"] },
    });
    fireEvent.click(
      screen.getByRole("button", { name: /friday-night dinner playlist/i }),
    );

    const page = mockSend.mock.calls.at(-1)?.[6];
    expect(page).toBe("playlists");
  });

  it("sends no section on an unrouted page", () => {
    renderWithProviders(<ChatPanel />, {
      routerProps: { initialEntries: ["/settings/account"] },
    });
    fireEvent.click(
      screen.getByRole("button", { name: /friday-night dinner playlist/i }),
    );

    const page = mockSend.mock.calls.at(-1)?.[6];
    expect(page).toBeUndefined();
  });

  it("matches the section without regard to case, as the router does", () => {
    renderWithProviders(<ChatPanel />, {
      routerProps: { initialEntries: ["/Playlists/xyz"] },
    });
    ask("Which of these are oldest?");

    const page = mockSend.mock.calls.at(-1)?.[6];
    expect(page).toBe("playlists");
  });

  it("renders streamed tokens into the assistant message", () => {
    renderWithProviders(<ChatPanel />);
    fireEvent.click(
      screen.getByRole("button", { name: /friday-night dinner playlist/i }),
    );

    const cb = lastCallbacks();
    act(() => {
      cb.onToken("Here's");
      cb.onToken(" a mix");
      cb.onDone();
    });

    expect(screen.getByText("Here's a mix")).toBeInTheDocument();
    // Done ends the stream: Regenerate appears only once nothing is streaming.
    expect(
      screen.getByRole("button", { name: /regenerate/i }),
    ).toBeInTheDocument();
    expect(useChatStore.getState().abortController).toBeNull();
  });

  it("surfaces a typed stream error on the assistant message", () => {
    renderWithProviders(<ChatPanel />);
    fireEvent.click(
      screen.getByRole("button", { name: /friday-night dinner playlist/i }),
    );

    act(() => lastCallbacks().onError("RATE_LIMIT_EXCEEDED", "slow down"));

    expect(screen.getByText("slow down")).toBeInTheDocument();
    expect(useChatStore.getState().messages.at(-1)?.error).toMatchObject({
      code: "RATE_LIMIT_EXCEEDED",
      message: "slow down",
    });
  });

  it("hides the controls row when there are no messages and no limit error", () => {
    renderWithProviders(<ChatPanel />);
    expect(
      screen.queryByRole("button", { name: /new conversation/i }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /regenerate/i }),
    ).not.toBeInTheDocument();
  });

  it("shows New conversation once messages exist and clears them on click", () => {
    seedMessages([
      { role: "user", content: "Hi" },
      { role: "assistant", content: "Hello" },
    ]);
    renderWithProviders(<ChatPanel />);

    fireEvent.click(screen.getByRole("button", { name: /new conversation/i }));
    expect(useChatStore.getState().messages).toEqual([]);
  });

  it("hides Regenerate when the last message is from the user", () => {
    seedMessages([{ role: "user", content: "Hi" }]);
    renderWithProviders(<ChatPanel />);
    expect(
      screen.queryByRole("button", { name: /regenerate/i }),
    ).not.toBeInTheDocument();
  });

  it("regenerates by replacing the last assistant message", () => {
    seedMessages([
      { role: "user", content: "Hi" },
      { role: "assistant", content: "wrong", id: "assistant-1" },
    ]);
    renderWithProviders(<ChatPanel />);

    fireEvent.click(screen.getByRole("button", { name: /regenerate/i }));

    const { messages } = useChatStore.getState();
    expect(messages).toHaveLength(2);
    expect(messages[1].role).toBe("assistant");
    expect(messages[1].id).not.toBe("assistant-1");
    expect(screen.queryByText("wrong")).not.toBeInTheDocument();
    // A new request re-asks the question without the discarded answer.
    expect(mockSend).toHaveBeenCalledTimes(1);
    expect(mockSend.mock.calls[0][0]).toEqual([
      { role: "user", content: "Hi" },
    ]);
  });

  it("offers no Regenerate for a reply to a confirmation, which has no question to ask again", () => {
    seedMessages([
      { role: "user", content: "Make it" },
      { role: "assistant", content: "Ready to approve." },
      { role: "assistant", content: "Done." },
    ]);
    renderWithProviders(<ChatPanel />);
    expect(
      screen.queryByRole("button", { name: /regenerate/i }),
    ).not.toBeInTheDocument();
  });

  describe("a stopped reply", () => {
    it("is not sent back when it has no text", () => {
      renderWithProviders(<ChatPanel />);
      ask(FRIDAY);
      act(() => lastCallbacks().onToken("\n"));
      click("Stop generating");
      ask("Just 20 tracks");

      expect(mockSend.mock.calls.at(-1)?.[0]).toEqual([
        { role: "user", content: FRIDAY },
        { role: "user", content: "Just 20 tracks" },
      ]);
    });

    it("keeps the text it had, on screen and in the next request", () => {
      renderWithProviders(<ChatPanel />);
      ask(FRIDAY);
      act(() => lastCallbacks().onToken("Here's a mix"));
      click("Stop generating");
      ask("Just 20 tracks");

      expect(screen.getByText("Here's a mix")).toBeInTheDocument();
      expect(mockSend.mock.calls.at(-1)?.[0]).toEqual([
        { role: "user", content: FRIDAY },
        { role: "assistant", content: "Here's a mix" },
        { role: "user", content: "Just 20 tracks" },
      ]);
    });

    it("shows the tool it stopped, and that it stopped", () => {
      renderWithProviders(<ChatPanel />);
      ask(FRIDAY);
      act(() => lastCallbacks().onToolStart("query_plays", "t1", "read"));
      expect(screen.getByText("Looking up your plays…")).toBeInTheDocument();
      click("Stop generating");

      expect(
        screen.getByText("Stopped looking up your plays"),
      ).toBeInTheDocument();
      expect(screen.getByText("Stopped")).toBeInTheDocument();
      expect(screen.queryByLabelText("Thinking")).not.toBeInTheDocument();
    });
  });

  describe("a confirmation", () => {
    const proposal = {
      id: "t1",
      name: "manage_playlist",
      kind: "write" as const,
      result: {
        status: "pending_confirmation",
        action_id: "a1",
        description: "Create playlist “Friday Mix”",
        confirm_label: "Create playlist",
        details: { changes: ["A new empty playlist is created"] },
      },
    };

    function renderProposal() {
      seedMessages([
        { role: "user", content: "Make it" },
        {
          role: "assistant",
          content: "Ready to approve.",
          toolCalls: [proposal],
        },
      ]);
      const queryClient = createTestQueryClient();
      const pages = ["/api/v1/playlists", "/api/v1/tracks", "/api/v1/tags"];
      for (const page of pages) seedQuery(queryClient, [page]);
      renderWithProviders(<ChatPanel />, { queryClient });
      return {
        readAgain: () =>
          pages.filter((page) => wasInvalidated(queryClient, [page])),
        pages,
      };
    }

    it.each<[string, () => void]>([
      ["it is done", () => lastCallbacks().onOpen()],
      [
        "it fails half-way",
        () => lastCallbacks().onError("TOOL_EXECUTION_ERROR", "It failed"),
      ],
      [
        "no answer says if it ran",
        () => lastCallbacks().onError("NETWORK_ERROR", "Offline"),
      ],
    ])("makes the pages read again when %s", async (_, end) => {
      const { readAgain, pages } = renderProposal();
      click("Create playlist");
      expect(readAgain()).toEqual([]);
      await act(async () => end());

      expect(readAgain()).toEqual(pages);
    });

    it("leaves the pages alone when nothing ran", async () => {
      const { readAgain } = renderProposal();
      click("Create playlist");
      await act(async () =>
        lastCallbacks().onError("RATE_LIMIT_EXCEEDED", "Slow down"),
      );
      click("Cancel");
      await act(async () => lastCallbacks().onOpen());

      expect(readAgain()).toEqual([]);
    });

    it("keeps the keyboard focus, on the outcome and then on the message", () => {
      renderProposal();
      const confirm = screen.getByRole("button", { name: "Create playlist" });
      confirm.focus();
      fireEvent.click(confirm);
      expect(document.activeElement).toHaveTextContent("Create playlist…");

      const stop = screen.getByRole("button", { name: "Stop generating" });
      stop.focus();
      fireEvent.click(stop);
      expect(
        screen.getByPlaceholderText(/ask about your music/i),
      ).toHaveFocus();
    });

    it("is settled when the server accepts it, before the reply ends", () => {
      renderProposal();
      click("Create playlist");
      expect(mockSend.mock.calls.at(-1)?.[3]).toEqual({
        action_id: "a1",
        approved: true,
      });
      expect(screen.getByText("Create playlist…")).toBeInTheDocument();
      expect(screen.queryByText("Confirmed")).not.toBeInTheDocument();

      act(() => lastCallbacks().onOpen());
      expect(screen.getByText("Confirmed")).toBeInTheDocument();

      click("Stop generating");
      expect(screen.getByText("Confirmed")).toBeInTheDocument();
    });

    it("stays confirmed when the reply after it fails", () => {
      renderProposal();
      click("Create playlist");
      act(() => {
        lastCallbacks().onOpen();
        lastCallbacks().onError("STREAM_ENDED", "It ended early");
      });

      expect(screen.getByText("Confirmed")).toBeInTheDocument();
      expect(screen.getByText("It ended early")).toBeInTheDocument();
    });

    it("says it may have run when it is stopped, and can be sent again", () => {
      renderProposal();
      click("Create playlist");
      click("Stop generating");

      expect(screen.queryByText("Create playlist…")).not.toBeInTheDocument();
      expect(
        screen.getByText(/this may already have run/i),
      ).toBeInTheDocument();
      expect(
        screen.getByRole("link", { name: "your playlists" }),
      ).toHaveAttribute("href", "/playlists");
      // The server drops the action either way, so Cancel could not undo it.
      expect(
        screen.queryByRole("button", { name: "Cancel" }),
      ).not.toBeInTheDocument();

      click("Try again");
      act(() => lastCallbacks().onOpen());
      expect(screen.getByText("Confirmed")).toBeInTheDocument();
    });

    it("does not claim that nothing ran when a second try finds it gone", () => {
      renderProposal();
      click("Create playlist");
      click("Stop generating");
      click("Try again");
      act(() =>
        lastCallbacks().onError(
          "ACTION_EXPIRED",
          "This action has expired. Please try again.",
        ),
      );

      expect(
        screen.getByText(/already acted on it, or it expired/i),
      ).toBeInTheDocument();
      expect(screen.queryByText(/nothing ran/i)).not.toBeInTheDocument();
      // The card says what to do, so the server's "try again" is not shown.
      expect(screen.queryByText(/please try again/i)).not.toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: "Try again" }),
      ).not.toBeInTheDocument();
    });

    it("says that nothing ran when it expired before the first try", () => {
      renderProposal();
      click("Create playlist");
      act(() => lastCallbacks().onError("ACTION_EXPIRED", "Expired"));

      expect(screen.getByText(/nothing ran/i)).toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: "Create playlist" }),
      ).not.toBeInTheDocument();
    });

    it.each(["RATE_LIMIT_EXCEEDED", "UNAUTHORIZED", "REQUEST_REJECTED"])(
      "can be sent again after %s, which comes before the action is read",
      (code) => {
        renderProposal();
        click("Create playlist");
        act(() => lastCallbacks().onError(code, "Slow down"));

        expect(
          screen.getByRole("button", { name: "Create playlist" }),
        ).toBeEnabled();
        expect(screen.getByRole("button", { name: "Cancel" })).toBeEnabled();
        expect(screen.queryByText(/may already have run/i)).toBeNull();
      },
    );

    it("offers no second try when the action itself failed", () => {
      renderProposal();
      click("Create playlist");
      act(() =>
        lastCallbacks().onError("TOOL_EXECUTION_ERROR", "The name is taken"),
      );

      expect(screen.getByText("Failed")).toBeInTheDocument();
      expect(screen.getByText("The name is taken")).toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: /create|try again/i }),
      ).not.toBeInTheDocument();
    });

    it("is cancelled only once the server answers", () => {
      renderProposal();
      click("Cancel");
      expect(screen.getByText("Cancelling…")).toBeInTheDocument();
      expect(screen.queryByText("Cancelled")).not.toBeInTheDocument();

      act(() => lastCallbacks().onOpen());
      expect(screen.getByText("Cancelled")).toBeInTheDocument();
    });

    it("is open again when the cancel is stopped, because nothing ran", () => {
      renderProposal();
      click("Cancel");
      click("Stop generating");

      expect(
        screen.getByRole("button", { name: "Create playlist" }),
      ).toBeEnabled();
      expect(screen.getByRole("button", { name: "Cancel" })).toBeEnabled();
    });
  });

  it("Escape closes the panel", () => {
    useChatStore.setState({ isPanelOpen: true });
    renderWithProviders(<ChatPanel />);

    fireEvent.keyDown(window, { key: "Escape" });
    expect(useChatStore.getState().isPanelOpen).toBe(false);
  });

  it("warns softly at 45 messages while sending still works", () => {
    seedMessages(
      Array.from({ length: 45 }, (_, i) => ({
        role: i % 2 === 0 ? "user" : "assistant",
        content: `msg ${i}`,
      })),
    );
    renderWithProviders(<ChatPanel />);

    expect(screen.getByRole("alert")).toHaveTextContent(/getting long/i);
    expect(screen.queryByText(/conversation is full/i)).not.toBeInTheDocument();

    const textarea = screen.getByPlaceholderText(/ask about your music/i);
    fireEvent.change(textarea, { target: { value: "one more" } });
    fireEvent.keyDown(textarea, { key: "Enter" });

    // The user turn plus the assistant placeholder.
    expect(useChatStore.getState().messages).toHaveLength(47);
  });

  it("says that the conversation is full before a send, and keeps the text", () => {
    seedMessages(
      Array.from({ length: 50 }, (_, i) => ({
        role: i % 2 === 0 ? "user" : "assistant",
      })),
    );
    renderWithProviders(<ChatPanel />);
    expect(screen.getByRole("alert")).toHaveTextContent(
      /conversation is full/i,
    );

    ask("one more question");
    expect(screen.getByPlaceholderText(/ask about your music/i)).toHaveValue(
      "one more question",
    );
    expect(mockSend).not.toHaveBeenCalled();

    // The way out stands out.
    const newButton = screen.getByRole("button", { name: "New conversation" });
    expect(newButton).toHaveAttribute("data-variant", "default");
    fireEvent.click(newButton);
    expect(useChatStore.getState().messages).toEqual([]);
    expect(screen.queryByText(/conversation is full/i)).not.toBeInTheDocument();
  });

  it("keeps room for the approval of what the last reply proposes", () => {
    seedMessages(
      Array.from({ length: 47 }, (_, i) => ({
        role: i % 2 === 0 ? "user" : "assistant",
      })),
    );
    renderWithProviders(<ChatPanel />);
    expect(screen.getByRole("alert")).toHaveTextContent(/1 message left/i);

    ask("Make it");
    act(() => {
      const reply = lastCallbacks();
      reply.onToolResult(
        "manage_playlist",
        "t1",
        {
          status: "pending_confirmation",
          action_id: "a1",
          description: "Create playlist “Friday Mix”",
          confirm_label: "Create playlist",
          details: { changes: ["It starts empty"] },
        },
        false,
      );
      reply.onDone();
    });

    // Full for questions, and still open for this decision.
    expect(screen.getByRole("alert")).toHaveTextContent(
      /conversation is full/i,
    );
    click("Create playlist");
    act(() => lastCallbacks().onOpen());
    expect(screen.getByText("Confirmed")).toBeInTheDocument();
    expect(useChatStore.getState().messages).toHaveLength(50);
  });

  it("takes no question at 48 messages, where its reply could propose too late", () => {
    seedMessages(
      Array.from({ length: 48 }, (_, i) => ({
        role: i % 2 === 0 ? "user" : "assistant",
      })),
    );
    renderWithProviders(<ChatPanel />);
    ask("one more question");

    expect(mockSend).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveTextContent(
      /conversation is full/i,
    );
  });
});
