import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { useLocation } from "react-router";

import type { WorkflowDefSchemaInput } from "#/api/generated/model";
import { getUpdateWorkflowApiV1WorkflowsWorkflowIdPatchMutationKey } from "#/api/generated/workflows/workflows";
import { resolveEditorEntry } from "#/lib/editor-entry";
import { toasts } from "#/lib/toasts";
import { useEditorStore } from "#/stores/editor-store";

/** The fetched existing workflow the editor hydrates from in the `load` intent. */
export interface LoadedWorkflow {
  id: string;
  definition: WorkflowDefSchemaInput;
}

/**
 * Populate the editor canvas from the entry-intent state machine
 * (see `lib/editor-entry.ts`):
 *
 *   load  → `loadWorkflow(def, id)` once the fetched workflow arrives
 *   seed  → adopt the pre-seeded draft as-is (import / future template-as-draft)
 *   blank → `resetWorkflow()` so a prior edit can't leak onto a fresh canvas
 *
 * The store survives navigation, so the intent is *declared* by the route (a
 * `:id` param → load) or the navigation that seeded it (a typed
 * `EDITOR_SEED_STATE` location-state → seed), never inferred from mount order.
 */
export function useEditorEntry(
  workflowId: string | null,
  workflow: LoadedWorkflow | undefined,
): void {
  const location = useLocation();
  const loadWorkflow = useEditorStore((s) => s.loadWorkflow);

  // `load`: hydrate from the fetched existing workflow when it arrives, and again
  // when a later read brings another definition, unless that would lose edits.
  const queryClient = useQueryClient();
  const openId = useRef<string>(undefined);
  const id = workflow?.id;
  const definition = workflow?.definition;
  useEffect(() => {
    if (!definition) return;
    const canvas = useEditorStore.getState();
    if (openId.current === id && canvas.workflowId === id && canvas.isDirty) {
      // A read can bring the user's own save before that save is answered.
      const isOwnSave = queryClient.isMutating({
        mutationKey:
          getUpdateWorkflowApiV1WorkflowsWorkflowIdPatchMutationKey(),
      });
      if (!isOwnSave) {
        toasts.info(
          "A newer version of this workflow was saved, and your unsaved edits are still here.",
          { id: "newer-workflow" },
        );
      }
      return;
    }
    openId.current = id;
    loadWorkflow(definition, id);
  }, [definition, id, loadWorkflow, queryClient]);

  // `blank` vs `seed` on a fresh `/workflows/new`. Reset only on a genuine blank
  // entry; a seed navigation (import) already handed the store a draft to keep.
  // Resolving the intent explicitly keeps this idempotent — the reset branch is
  // reachable only when the location is itself a no-seed `/workflows/new`, which
  // is exactly when a fresh canvas is wanted, so an in-progress draft is never
  // wiped by a re-render.
  useEffect(() => {
    if (resolveEditorEntry(workflowId, location.state) === "blank") {
      useEditorStore.getState().resetWorkflow();
    }
  }, [workflowId, location.state]);
}
