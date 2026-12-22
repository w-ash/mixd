import { RotateCcw } from "lucide-react";
import { useEffect, useLayoutEffect, useRef } from "react";

import { Button } from "#/components/ui/button";
import type { ChatMessage as ChatMessageType } from "#/stores/chat-store";

import { ChatMessage } from "./ChatMessage";

/** How near the end still counts as at the end, in pixels. */
const END_TOLERANCE = 32;

export function ChatMessageList({
  messages,
  onConfirm,
  onCancel,
  onSendMessage,
  onRegenerate,
}: {
  messages: ChatMessageType[];
  onConfirm?: (actionId: string) => void;
  onCancel?: (actionId: string) => void;
  onSendMessage?: (text: string) => void;
  /** Absent when the last reply has no question to ask again. */
  onRegenerate?: () => void;
}) {
  const listRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const followsEnd = useRef(true);
  const shownLastId = useRef<string>(undefined);

  // Follow the reply as it grows, until the user scrolls up to read. A new
  // message always comes into view. This scrolls the list only, never the page.
  useLayoutEffect(() => {
    const list = listRef.current;
    if (!list) return;
    const lastId = messages.at(-1)?.id;
    if (lastId !== shownLastId.current) followsEnd.current = true;
    shownLastId.current = lastId;
    if (followsEnd.current) list.scrollTop = list.scrollHeight;
  }, [messages]);

  // A card can grow after its message is complete, when its progress
  // arrives. What
  // the user opens with a click grows too, and must not move under the pointer.
  useEffect(() => {
    const list = listRef.current;
    const content = contentRef.current;
    if (!list || !content) return;
    const sizes = new ResizeObserver(() => {
      if (followsEnd.current) list.scrollTop = list.scrollHeight;
    });
    sizes.observe(list);
    sizes.observe(content);
    const stopFollowing = () => {
      followsEnd.current = false;
    };
    content.addEventListener("click", stopFollowing);
    return () => {
      sizes.disconnect();
      content.removeEventListener("click", stopFollowing);
    };
  }, []);

  return (
    <div
      ref={listRef}
      role="log"
      aria-label="Conversation"
      onScroll={({ currentTarget: list }) => {
        followsEnd.current =
          list.scrollHeight - list.scrollTop - list.clientHeight <
          END_TOLERANCE;
      }}
      className="min-h-0 flex-1 overflow-y-auto overscroll-contain"
    >
      <div
        ref={contentRef}
        className="mx-auto flex max-w-3xl flex-col gap-4 p-4"
      >
        {messages.map((m) => (
          <ChatMessage
            key={m.id}
            message={m}
            onConfirm={onConfirm}
            onCancel={onCancel}
            onSendMessage={onSendMessage}
          />
        ))}
        {onRegenerate && (
          <Button
            size="sm"
            variant="ghost"
            className="mobile-tap-area -mt-2 -ml-2.5 self-start text-xs text-text-muted"
            onClick={onRegenerate}
          >
            <RotateCcw className="size-3.5" />
            Regenerate
          </Button>
        )}
      </div>
    </div>
  );
}
