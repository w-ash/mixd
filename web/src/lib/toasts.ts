/**
 * Composable toast layer.
 *
 * Components call `toasts.success` / `toasts.error` / `toasts.promise` for
 * explicit notifications. Mutations should prefer declaring
 * `meta: { errorLabel }` on the mutation — the global `MutationCache.onError`
 * handler formats and shows the toast automatically.
 *
 * `formatApiError` maps known `ApiError.code` values to friendly titles so
 * infrastructure errors (rate limit, database unavailable, …) render
 * consistently everywhere they surface.
 */

import type { Mutation } from "@tanstack/react-query";
import type { CSSProperties, MouseEvent, ReactNode } from "react";
import { toast } from "sonner";

import { ApiError } from "#/api/client";
import { operationSpec, runPath } from "#/lib/operation-types";
import { pluralize } from "#/lib/pluralize";

export interface ToastAction {
  label: string;
  /** The toast closes after the click, unless the event is prevented. */
  onClick: (event: MouseEvent) => void;
}

export interface ToastOptions {
  description?: ReactNode;
  id?: string | number;
  action?: ToastAction;
  duration?: number;
  /**
   * Fires when the toast closes because its `duration` elapsed — NOT on manual
   * dismiss or action click. Sonner pauses the duration countdown on hover /
   * window-blur, so this is the pause-aware deadline to hang a deferred commit
   * on (vs. a raw `setTimeout`, which keeps ticking while the toast is paused).
   */
  onAutoClose?: () => void;
  /** Fires when the user closes the toast, or `toasts.dismiss` does. */
  onDismiss?: () => void;
  actionButtonStyle?: CSSProperties;
}

/**
 * Message for a connect-flow's inline error: `ApiError.message`, a generic
 * fallback for any other truthy error, or `null` for none.
 */
export function connectErrorMessage(error: unknown): string | null {
  if (error instanceof ApiError) return error.message;
  if (error) return "Something went wrong. Please try again.";
  return null;
}

/** Human-readable `{ title, description }` for any thrown error. */
export function formatApiError(err: unknown): {
  title: string;
  description?: string;
} {
  if (err instanceof ApiError) {
    switch (err.code) {
      case "DATABASE_UNAVAILABLE":
        return {
          title: "Database unavailable",
          description: "We'll retry automatically. Your changes aren't lost.",
        };
      case "CONNECTOR_NOT_AVAILABLE":
        return {
          title: "Service unavailable",
          description: err.message,
        };
      case "CONNECTOR_NOT_CONNECTED":
        return { title: "Not connected", description: err.message };
      case "CONNECTOR_RECONNECT":
      case "CONNECTOR_SCOPE_MISSING":
        return { title: "Reconnect needed", description: err.message };
      case "SYNC_RUNNING":
        return { title: "Already syncing", description: err.message };
      case "VALIDATION_ERROR":
      case "VALIDATION_FAILED":
        return { title: "Invalid input", description: err.message };
      case "NOT_FOUND":
        return { title: "Not found", description: err.message };
      case "UNAUTHORIZED":
        return { title: "Signed out", description: "Please sign in again." };
      case "FORBIDDEN":
        return {
          title: "Not allowed",
          description: err.message,
        };
      case "RATE_LIMITED":
        return {
          title: "Too many requests",
          description: "Please try again in a moment.",
        };
      default:
        return { title: err.message };
    }
  }
  if (err instanceof Error) return { title: err.message };
  return { title: "Something went wrong" };
}

/**
 * Per-item failure count carried on a *live* terminal SSE event.
 *
 * The stream has no `partial` terminal type: the backend maps a partial run onto
 * the `complete` event and rides the failure count in `counts.errors`
 * (`_push_terminal_event`, deliberate — the SSE vocabulary is shared with the
 * workflow streams). So this number is a foreground watcher's ONLY signal that a
 * finished run lost items; ignoring it toasts a lossy run as a clean success.
 *
 * Polled surfaces read `run.issues.length` off the audit row instead — that one
 * knows the real `partial` status and carries the per-item detail.
 */
export function issueCountFromCounts(
  counts: Record<string, unknown> | null | undefined,
): number {
  const errors = counts?.errors;
  return typeof errors === "number" && errors > 0 ? errors : 0;
}

/** Run-terminal toast title from its counts, with a generic fallback for
 *  operation types that have no dedicated spec (so announce-all never crashes
 *  on an unknown type). */
function runTitle(
  operationType: string,
  counts: Record<string, unknown>,
  failed: boolean,
  issueCount: number,
): string {
  const spec = operationSpec(operationType);
  if (!spec) return failed ? "Operation failed" : "Operation complete";
  const count = spec.countKeys
    .map((key) => counts[key])
    .find((value) => typeof value === "number");
  const title = spec.title(count ?? 0, counts);
  if (title !== null) return title;
  if (failed) return `${spec.label} failed`;
  return issueCount > 0
    ? `${spec.label}: nothing changed`
    : "Already up to date";
}

export const toasts = {
  success(title: string, options: ToastOptions = {}) {
    toast.success(title, options);
  },

  /** Formats an arbitrary error into description; shows under `title`. */
  error(title: string, error: unknown, options: ToastOptions = {}) {
    const { description } = formatApiError(error);
    toast.error(title, { description, ...options });
  },

  /** Plain error without a thrown exception (UX messages, validation, etc.). */
  message(title: string, options: ToastOptions = {}) {
    toast.error(title, options);
  },

  info(title: string, options: ToastOptions = {}) {
    toast.info(title, options);
  },

  /** Spinner that stays until another call with the same `id` replaces it. */
  loading(title: string, options: ToastOptions = {}) {
    toast.loading(title, options);
  },

  /** Dismiss a toast by id (e.g. a deferred-action snackbar that's been preempted). */
  dismiss(id: string | number) {
    toast.dismiss(id);
  },

  /**
   * Sonner's promise toast — loading → success / error in one call.
   * Use for long-running operations where the pending state matters
   * (syncs, imports, multi-step flows).
   */
  promise<T>(
    promise: Promise<T>,
    messages: {
      loading: string;
      success: string | ((result: T) => string);
      error?: string | ((err: unknown) => string);
    },
  ) {
    return toast.promise(promise, {
      loading: messages.loading,
      success: messages.success,
      error: messages.error ?? ((err) => formatApiError(err).title),
    });
  },

  /**
   * Post-run completion toast for any v0.7.7 OperationRun-backed flow.
   *
   * Variant rules:
   * - 0 issues → success toast, no action
   * - ≥1 issues → warning toast with "View log" action that navigates
   *   to /settings/activity?run=<runId>
   * - error → error toast with the same action
   *
   * The default "View log" action is omitted when ``runId`` is null (e.g., the
   * audit row couldn't be persisted) so the toast doesn't deep-link nowhere.
   * Pass ``action`` to override it (e.g. "Retry failed only").
   *
   * ``operationType`` is a plain string: known types get a tailored title from
   * {@link operationSpec}; anything else falls back to a generic phrase, so
   * the global operations watcher can announce any run.
   */
  runCompleted({
    operationType,
    counts,
    issueCount,
    runId,
    failed = false,
    onNavigate,
    action: actionOverride,
  }: {
    operationType: string;
    counts: Record<string, unknown>;
    issueCount: number;
    runId: string | null;
    failed?: boolean;
    onNavigate: (path: string) => void;
    /** Replaces the default "View log" action when provided. */
    action?: ToastAction;
  }) {
    const title = runTitle(operationType, counts, failed, issueCount);
    const description =
      issueCount > 0
        ? `${pluralize(issueCount, "item")} had issues`
        : undefined;
    const defaultAction: ToastAction | undefined =
      runId !== null && (issueCount > 0 || failed)
        ? {
            label: "View log",
            onClick: () => onNavigate(runPath({ id: runId })),
          }
        : undefined;
    const action = actionOverride ?? defaultAction;

    if (failed) {
      toast.error(title, { description, action });
    } else if (issueCount > 0) {
      toast.warning(title, { description, action });
    } else {
      toast.success(title, { description });
    }
  },
};

/**
 * `MutationCache.onError` handler.
 *
 * Reads two optional `meta` fields on the mutation:
 *   - `errorLabel`: string — the toast title. Falls back to a generic message.
 *   - `suppressErrorToast`: true — skip the global toast when the caller
 *     already shows an inline error (e.g., form-level field errors).
 */
export function createMutationErrorHandler() {
  return (
    error: unknown,
    _variables: unknown,
    _context: unknown,
    mutation: Mutation<unknown, unknown, unknown, unknown>,
  ) => {
    const meta = mutation.meta;
    if (meta?.suppressErrorToast) return;
    const label =
      typeof meta?.errorLabel === "string"
        ? meta.errorLabel
        : "Something went wrong";
    toasts.error(label, error);
  };
}
