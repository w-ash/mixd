import { ChatCard } from "#/components/chat/ChatCard";
import { ChatNotice } from "#/components/chat/ChatNotice";
import {
  ConfirmationControls,
  type ConfirmationWords,
} from "#/components/chat/ConfirmationControls";
import { GenericToolResultCard } from "#/components/chat/ToolResultCard";
import { cn } from "#/lib/utils";
import { isSettled, useChatStore } from "#/stores/chat-store";

const words = (confirmLabel: string): ConfirmationWords => ({
  confirm: confirmLabel,
  confirming: `${confirmLabel}…`,
  confirmed: "Confirmed",
  cancel: "Cancel",
  cancelling: "Cancelling…",
  cancelled: "Cancelled",
});

interface ConfirmationCardProps {
  actionId: string;
  description: string;
  /** What the approve button says: the action, such as "Delete playlist". */
  confirmLabel: string;
  details: Record<string, unknown>;
  toolName: string;
  onConfirm: (actionId: string) => void;
  onCancel: (actionId: string) => void;
}

/** Narrow an unknown detail value to `string[]` (the before/after lines). */
function asChanges(value: unknown): string[] | undefined {
  if (Array.isArray(value) && value.every((item) => typeof item === "string")) {
    return value as string[];
  }
  return undefined;
}

/** Narrow an unknown detail value to a non-empty string. */
function asString(value: unknown): string | undefined {
  return typeof value === "string" && value.length > 0 ? value : undefined;
}

/**
 * Approval gate for a mutating tool (create/update/delete a playlist, tag, or
 * workflow). Write tools return a STANDARD `details` shape — `changes` (a
 * before/after line list), an optional `severity`, and an optional `warning` —
 * so the confirmation is a real decision, never a rubber stamp. Any `warning`
 * surfaces in a banner BEFORE the Confirm button (so vague approvals never train
 * users to click yes); `severity: "destructive"` escalates its styling to the
 * red alert treatment, while a soft warning gets a muted banner.
 * Tools without the standard shape fall back to the generic key/value display.
 */
export function ConfirmationCard({
  actionId,
  description,
  confirmLabel,
  details,
  toolName,
  onConfirm,
  onCancel,
}: ConfirmationCardProps) {
  // The card owns its confirmation state directly (no prop-drilling): the
  // panel's handlers write confirmationStates keyed by action_id.
  const state = useChatStore(
    (s) => s.confirmationStates[actionId] ?? "pending",
  );

  // A change that only repeats the title says nothing more.
  const changes = asChanges(details.changes)?.filter(
    (line) => line !== description,
  );
  const isDestructive = asString(details.severity) === "destructive";
  const warning = asString(details.warning);

  return (
    <ChatCard
      variant={isDestructive ? "destructive" : "primary"}
      isSettled={isSettled(state)}
      title={description}
    >
      {changes ? (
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
      ) : (
        <GenericToolResultCard result={details} />
      )}

      {warning && !isSettled(state) && (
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
      )}

      <ConfirmationControls
        state={state}
        toolName={toolName}
        words={words(confirmLabel)}
        isDestructive={isDestructive}
        onConfirm={() => onConfirm(actionId)}
        onCancel={() => onCancel(actionId)}
      />
    </ChatCard>
  );
}
