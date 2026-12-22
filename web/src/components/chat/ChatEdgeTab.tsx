import { MessageCircle } from "lucide-react";

import { useChatStore } from "#/stores/chat-store";

/**
 * The closed state of the desktop assistant panel: a slim rail on the right edge
 * that opens it.
 */
export function ChatEdgeTab() {
  const togglePanel = useChatStore((s) => s.togglePanel);

  return (
    <button
      type="button"
      onClick={togglePanel}
      className="sticky top-0 flex h-screen w-10 shrink-0 cursor-pointer items-center justify-center border-l border-border bg-surface-sunken transition-colors hover:bg-surface-elevated"
      aria-label="Open chat assistant"
    >
      <MessageCircle className="size-[18px] text-text-muted" />
    </button>
  );
}
