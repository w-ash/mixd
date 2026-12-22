import { fireEvent } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ChatMessage } from "#/stores/chat-store";
import { renderWithProviders, screen } from "#/test/test-utils";

import { ChatMessageList } from "./ChatMessageList";

const QUESTION: ChatMessage = { id: "u1", role: "user", content: "Hi" };
const reply = (content: string): ChatMessage => ({
  id: "a1",
  role: "assistant",
  content,
  isStreaming: true,
});

/** jsdom has no layout, so the test sets the height that the content takes. */
function setHeights(content: number, visible = 400) {
  const list = screen.getByRole("log");
  Object.defineProperty(list, "scrollHeight", {
    value: content,
    configurable: true,
  });
  Object.defineProperty(list, "clientHeight", {
    value: visible,
    configurable: true,
  });
  return list;
}

/** Report a size change, as the browser does when the content grows. */
let reportResize: () => void;

describe("ChatMessageList", () => {
  let list: HTMLElement;
  let show: (messages: ChatMessage[], contentHeight: number) => void;

  beforeEach(() => {
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(callback: () => void) {
          reportResize = callback;
        }
        observe() {}
        disconnect() {}
      },
    );
    const { rerender } = renderWithProviders(
      <ChatMessageList messages={[QUESTION, reply("One")]} />,
    );
    list = setHeights(500);
    show = (messages, contentHeight) => {
      setHeights(contentHeight);
      rerender(<ChatMessageList messages={messages} />);
    };
  });

  afterEach(() => vi.unstubAllGlobals());

  it("follows the reply as it grows", () => {
    show([QUESTION, reply("One two")], 700);
    expect(list.scrollTop).toBe(700);
  });

  it("stays where the user scrolled to, until the next message", () => {
    list.scrollTop = 0;
    fireEvent.scroll(list);
    show([QUESTION, reply("One two")], 700);
    expect(list.scrollTop).toBe(0);

    show([QUESTION, reply("One two"), { ...QUESTION, id: "u2" }], 800);
    expect(list.scrollTop).toBe(800);
  });

  it("keeps the end in view when a card loads after the reply", () => {
    setHeights(900);
    reportResize();
    expect(list.scrollTop).toBe(900);
  });

  it("moves nothing when a click in the list opens more content", () => {
    list.scrollTop = 100;
    fireEvent.click(screen.getByText("One"));
    setHeights(900);
    reportResize();
    expect(list.scrollTop).toBe(100);
  });

  it("follows a reply that replaces the last one", () => {
    fireEvent.click(screen.getByText("One"));
    show([QUESTION, { ...reply(""), id: "a2" }], 450);
    expect(list.scrollTop).toBe(450);
  });
});
