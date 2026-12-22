import { ArrowUp, Square } from "lucide-react";
import { useCallback, useRef, useState } from "react";

import { IconButton } from "#/components/ui/icon-button";
import { useIsMobile } from "#/hooks/useIsMobile";
import { cn } from "#/lib/utils";

export function ChatInput({
  onSubmit,
  isStreaming,
  isFull,
  onStop,
}: {
  onSubmit: (text: string) => void;
  isStreaming: boolean;
  /** No room for another question. What the user typed stays, to copy. */
  isFull: boolean;
  onStop: () => void;
}) {
  const [value, setValue] = useState("");
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const isMobile = useIsMobile();
  const canSend = value.trim().length > 0 && !isStreaming && !isFull;

  const handleSubmit = useCallback(() => {
    if (!canSend) return;
    onSubmit(value.trim());
    setValue("");
    if (textareaRef.current) {
      textareaRef.current.style.height = "auto";
    }
  }, [value, canSend, onSubmit]);

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSubmit();
    }
  };

  const resize = () => {
    const el = textareaRef.current;
    if (el) {
      el.style.height = "auto";
      el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
    }
  };

  // Stop becomes a disabled Send, which can't hold the focus. A tap has no focus
  // to keep, and moving it would open the phone's keyboard.
  const handleStop = (event: React.MouseEvent) => {
    onStop();
    if (!isMobile || event.detail === 0) textareaRef.current?.focus();
  };

  return (
    <div
      className={cn(
        "flex items-end gap-2 rounded-2xl border border-input bg-surface-elevated py-2 pr-2 pl-4",
        "transition-[border-color,box-shadow] duration-150",
        "focus-within:border-ring focus-within:ring-1 focus-within:ring-ring",
      )}
    >
      <textarea
        ref={textareaRef}
        value={value}
        onChange={(e) => {
          setValue(e.target.value);
          resize();
        }}
        onKeyDown={handleKeyDown}
        aria-label="Message to the assistant"
        placeholder="Ask about your music…"
        rows={1}
        className={cn(
          "min-w-0 flex-1 resize-none self-center bg-transparent py-1 font-body text-base leading-normal lg:text-sm",
          "text-text placeholder:text-text-muted focus:outline-none",
        )}
      />
      {isStreaming ? (
        <IconButton
          label="Stop generating"
          variant="secondary"
          onClick={handleStop}
        >
          <Square className="size-3.5 fill-current" />
        </IconButton>
      ) : (
        <IconButton
          label="Send message"
          variant="default"
          onClick={handleSubmit}
          disabled={!canSend}
        >
          <ArrowUp />
        </IconButton>
      )}
    </div>
  );
}
