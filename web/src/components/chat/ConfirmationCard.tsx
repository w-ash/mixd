import { ChatCard } from "#/components/chat/ChatCard";
import {
  ConfirmationControls,
  type ConfirmationWords,
} from "#/components/chat/ConfirmationControls";
import {
  ProposalChanges,
  ProposalWarning,
} from "#/components/chat/ProposalNotes";
import { GenericToolResultCard } from "#/components/chat/ToolResultCard";
import { isSettled, proposalNotes, useChatStore } from "#/stores/chat-store";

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

  const { changes, warning } = proposalNotes(details);
  const isDestructive = details.severity === "destructive";

  return (
    <ChatCard
      variant={isDestructive ? "destructive" : "primary"}
      isSettled={isSettled(state)}
      title={description}
    >
      {changes ? (
        // A change that only repeats the title says nothing more.
        <ProposalChanges
          changes={changes.filter((line) => line !== description)}
        />
      ) : (
        <GenericToolResultCard result={details} />
      )}

      {warning && !isSettled(state) && (
        <ProposalWarning warning={warning} isDestructive={isDestructive} />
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
