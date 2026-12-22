import { useState } from "react";
import { ConfirmationCard } from "#/components/chat/ConfirmationCard";
import { OperationProgressCard } from "#/components/chat/cards/OperationProgressCard";
import { isOperationStartedResult } from "#/components/chat/cards/operation-progress-types";
import { WorkflowPreviewCard } from "#/components/chat/cards/WorkflowPreviewCard";
import {
  findSaveProposal,
  hasGeneratePreview,
  isGenerateWorkflowResult,
  isPendingConfirmation,
  projectSaveDetails,
} from "#/components/chat/cards/workflow-preview-types";
import { ScrollRegion } from "#/components/chat/ScrollRegion";
import { Button } from "#/components/ui/button";
import { formatCount, formatDateTime, formatMetricValue } from "#/lib/format";
import type { ToolCall } from "#/stores/chat-store";

// --- Generic renderer (default for every tool without a bespoke card) ---

/** Rows to show before the user asks for the rest. */
const ROW_LIMIT = 5;

/** Ids, codes and cursors are for the model. They tell the user nothing. */
const MODEL_ONLY_KEY = /(^|_)(ids?|mbid|isrc|cursor)$/;

const ISO_DATE_TIME = /^\d{4}-\d{2}-\d{2}T/;

const YEAR_KEY = /(^|_)year$/;

/** The fields worth showing: not model-only, and not empty. */
function visibleEntries(record: Record<string, unknown>): [string, unknown][] {
  return Object.entries(record).filter(
    ([key, value]) =>
      !MODEL_ONLY_KEY.test(key) &&
      value !== null &&
      value !== undefined &&
      value !== "",
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function formatGenericValue(value: unknown, key = ""): string {
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (Array.isArray(value)) {
    return value.map((item) => formatGenericValue(item, key)).join(", ");
  }
  if (isRecord(value)) {
    return visibleEntries(value)
      .map(([k, v]) => `${formatGenericKey(k)}: ${formatGenericValue(v, k)}`)
      .join(" · ");
  }
  if (typeof value === "string" && ISO_DATE_TIME.test(value)) {
    return formatDateTime(value);
  }
  if (YEAR_KEY.test(key)) return String(value ?? "—");
  return formatMetricValue(value);
}

function formatGenericKey(key: string): string {
  return key.replaceAll("_", " ");
}

function GenericListTable({ rows }: { rows: Record<string, unknown>[] }) {
  const [showAll, setShowAll] = useState(false);
  const keys = new Set(
    rows.flatMap((row) => visibleEntries(row).map(([key]) => key)),
  );
  // A track reads as one thing, so its artists go under its title.
  const subtitle = keys.has("title") && keys.has("artists") ? "artists" : null;
  const columns = [...keys].filter((key) => key !== subtitle);
  return (
    <>
      <ScrollRegion label="Results">
        <table className="w-full text-xs">
          <thead>
            <tr className="border-b border-border text-left">
              {columns.map((col) => (
                <th
                  key={col}
                  className="py-1.5 pr-3 font-display font-medium text-text-muted last:pr-0"
                >
                  {formatGenericKey(col)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.slice(0, showAll ? undefined : ROW_LIMIT).map((row, i) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: rows are static render-once data
              <tr key={i} className="border-b border-border-muted align-top">
                {columns.map((col) => (
                  <td key={col} className="py-1.5 pr-3 tabular-nums last:pr-0">
                    {formatGenericValue(row[col], col)}{" "}
                    {subtitle && col === "title" && (
                      <span className="block text-text-muted">
                        {formatGenericValue(row[subtitle])}
                      </span>
                    )}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </ScrollRegion>
      {!showAll && rows.length > ROW_LIMIT && (
        <Button size="sm" variant="ghost" onClick={() => setShowAll(true)}>
          Show all {formatCount(rows.length)}
        </Button>
      )}
    </>
  );
}

export function GenericToolResultCard({
  result,
}: {
  result: Record<string, unknown>;
}) {
  const entries = visibleEntries(result);
  if (entries.length === 0) return null;
  const scalars = entries.filter(([, v]) => !Array.isArray(v));
  const lists = entries.filter((entry): entry is [string, unknown[]] =>
    Array.isArray(entry[1]),
  );

  return (
    <div className="w-full space-y-2 text-xs text-text">
      {scalars.length > 0 && (
        <div className="space-y-1">
          {scalars.map(([key, value]) => (
            <div key={key} className="flex justify-between gap-4">
              <span className="shrink-0 text-text-muted">
                {formatGenericKey(key)}
              </span>
              <span className="min-w-0 break-words text-right tabular-nums">
                {formatGenericValue(value, key)}
              </span>
            </div>
          ))}
        </div>
      )}
      {lists.map(([key, items]) => (
        <div key={key} className="space-y-1">
          {lists.length > 1 && (
            <p className="font-display font-medium text-text-muted">
              {formatGenericKey(key)}
            </p>
          )}
          {items.length === 0 ? (
            <p className="text-text-muted">none</p>
          ) : items.every(isRecord) ? (
            <GenericListTable rows={items} />
          ) : (
            <p>{formatGenericValue(items)}</p>
          )}
        </div>
      ))}
    </div>
  );
}

// --- Main dispatcher ---

export function ToolResultCard({
  toolCall,
  messageId,
  siblingToolCalls,
  onConfirm,
  onCancel,
  onSendMessage,
}: {
  toolCall: ToolCall;
  /** Id of the containing message — lets cards find their triggering prompt. */
  messageId?: string;
  /** All tool calls of the containing message — sibling context for dispatch. */
  siblingToolCalls?: ToolCall[];
  onConfirm?: (actionId: string) => void;
  onCancel?: (actionId: string) => void;
  onSendMessage?: (text: string) => void;
}) {
  if (toolCall.result === undefined || toolCall.isError) return null;
  const result = toolCall.result;

  // This is a hand-written routing chain, not a name→card map — when a second
  // bespoke card lands, convert this to a `Record<toolName, Card>` dispatch.
  //
  // The workflow preview owns the save affordance (Save/Discard on the card),
  // so a sibling save proposal renders nothing of its own.
  if (
    toolCall.name === "generate_workflow_def" &&
    isGenerateWorkflowResult(result)
  ) {
    return (
      <WorkflowPreviewCard
        toolCallId={toolCall.id}
        messageId={messageId}
        result={result}
        saveProposal={findSaveProposal(siblingToolCalls)}
        onConfirm={onConfirm}
        onCancel={onCancel}
        onSendMessage={onSendMessage}
      />
    );
  }

  // Mutation tools return pending_confirmation → render the approval gate.
  if (isPendingConfirmation(result) && onConfirm && onCancel) {
    if (
      toolCall.name === "save_workflow" &&
      hasGeneratePreview(siblingToolCalls)
    ) {
      return null; // the preview card in this message is the approval gate
    }
    const details =
      toolCall.name === "save_workflow"
        ? projectSaveDetails(result.details)
        : result.details;
    return (
      <ConfirmationCard
        actionId={result.action_id}
        description={result.description}
        confirmLabel={result.confirm_label}
        details={details}
        toolName={toolCall.name}
        onConfirm={onConfirm}
        onCancel={onCancel}
      />
    );
  }

  // A long-running tool's confirmation reports a started background operation —
  // render live SSE progress inline instead of a static key/value dump.
  if (isOperationStartedResult(result)) {
    return <OperationProgressCard result={result} />;
  }

  // Every read tool renders through the generic key/value card until a bespoke
  // mixd card is added here.
  return isRecord(result) ? <GenericToolResultCard result={result} /> : null;
}
