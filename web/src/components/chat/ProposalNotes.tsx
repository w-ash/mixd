import { ChatNotice } from "#/components/chat/ChatNotice";
import { cn } from "#/lib/utils";
import type { ProposalNotes } from "#/stores/chat-store";

/** What a proposed action changes, one line each. */
export function ProposalChanges({
  changes,
}: Required<Pick<ProposalNotes, "changes">>) {
  return (
    <ul className="space-y-1 font-body text-sm text-text-muted">
      {changes.map((line, index) => (
        <li
          // biome-ignore lint/suspicious/noArrayIndexKey: changes are static render-once lines that may repeat
          key={index}
          className="flex gap-2"
        >
          <span
            aria-hidden="true"
            className="mt-2 size-1 shrink-0 rounded-full bg-text-faint"
          />
          <span className="min-w-0 break-words">{line}</span>
        </li>
      ))}
    </ul>
  );
}

/** What the user must know before confirming. Render it above the buttons. */
export function ProposalWarning({
  warning,
  isDestructive = false,
}: Required<Pick<ProposalNotes, "warning">> & { isDestructive?: boolean }) {
  return (
    <ChatNotice
      role="alert"
      isError={isDestructive}
      className={cn(
        "mt-3 rounded-md px-3 py-2",
        isDestructive ? "bg-destructive/10 text-text" : "bg-text-faint/10",
      )}
    >
      {warning}
    </ChatNotice>
  );
}
