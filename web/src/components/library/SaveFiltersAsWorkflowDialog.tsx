import { useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router";

import type { ConnectorMetadataSchema } from "#/api/generated/model";
import { useCreateWorkflowApiV1WorkflowsPost } from "#/api/generated/workflows/workflows";
import { ServiceMenu } from "#/components/shared/ServiceMenu";
import { Button } from "#/components/ui/button";
import {
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "#/components/ui/dialog";
import { Input } from "#/components/ui/input";
import { ResponsiveDialog } from "#/components/ui/responsive-dialog";
import { useServicesWith } from "#/hooks/useConnectors";
import type { LibraryFilterState } from "#/lib/filters-to-workflow";
import {
  DEFAULT_LIMIT,
  filtersToWorkflowDef,
  summarizeFilters,
} from "#/lib/filters-to-workflow";
import { toasts } from "#/lib/toasts";
import { writeWorkflowDetail } from "#/lib/workflow-queries";

interface SaveFiltersAsWorkflowDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  filters: LibraryFilterState;
  /** The Library also has a search, a source or a play filter on, which a
   * workflow can't express. */
  isPartial?: boolean;
}

/**
 * Name-and-save dialog that turns the current Library filter state into a
 * persisted workflow. On success, navigates to the editor pre-populated with
 * the newly-created workflow (route: `/workflows/:id/edit`).
 *
 * Error handling: the create mutation's error is surfaced inline in the
 * dialog footer. The user stays on the dialog and can retry — consistent
 * with ConfirmationDialog-style interactions elsewhere in the app.
 *
 * Mount it only while it is open: the form fields are plain local state, so
 * a fresh mount is what starts them empty.
 */
export function SaveFiltersAsWorkflowDialog({
  open,
  onOpenChange,
  filters,
  isPartial = false,
}: SaveFiltersAsWorkflowDialogProps) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");

  // The dialog renders its own inline error, so the global toast would be a
  // duplicate report of the same failure.
  const mutation = useCreateWorkflowApiV1WorkflowsPost({
    mutation: { meta: { suppressErrorToast: true } },
  });

  const targets = useServicesWith("playlist_export");

  const trimmedName = name.trim();
  const canSave =
    trimmedName.length > 0 &&
    !mutation.isPending &&
    !targets.isLoading &&
    !targets.isLoadingError;

  const handleSave = (service: ConnectorMetadataSchema | null) => {
    const definition = filtersToWorkflowDef(filters, {
      name: trimmedName,
      description: description.trim() || undefined,
      service: service?.name,
    });
    mutation.mutate(
      { data: { definition } },
      {
        onSuccess: async (response) => {
          if (response.status === 201) {
            await writeWorkflowDetail(
              queryClient,
              response.data.id,
              response.data,
              response.headers,
            );
            onOpenChange(false);
            toasts.success(`Saved "${trimmedName}"`);
            navigate(`/workflows/${response.data.id}/edit`);
          }
        },
      },
    );
  };

  const filterSummary = summarizeFilters(filters);

  return (
    <ResponsiveDialog open={open} onOpenChange={onOpenChange}>
      <DialogHeader>
        <DialogTitle>Save as Workflow</DialogTitle>
        <DialogDescription>
          Turn your current Library filters into a reusable workflow you can
          schedule or re-run from the workflow editor.
        </DialogDescription>
      </DialogHeader>

      <div className="space-y-4 py-2">
        <div className="space-y-1.5">
          <label
            htmlFor="save-workflow-name"
            className="block font-display text-xs uppercase tracking-wider text-text-muted"
          >
            Name
          </label>
          <Input
            id="save-workflow-name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="My Starred Chill"
            autoFocus
          />
        </div>

        <div className="space-y-1.5">
          <label
            htmlFor="save-workflow-description"
            className="block font-display text-xs uppercase tracking-wider text-text-muted"
          >
            Description (optional)
          </label>
          <Input
            id="save-workflow-description"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder={filterSummary}
          />
        </div>

        <p className="text-xs text-text-muted">
          {filterSummary}. It takes the {DEFAULT_LIMIT} songs that you rated
          last.{" "}
          {isPartial &&
            "Your search, source and play filters are not part of it. "}
          {!filters.preference
            ? "It starts from the songs you rated Yah or Star. You can choose other ratings in the workflow editor."
            : "Edit the graph in the workflow editor after saving to add a schedule, change the output destination, or adjust nodes."}
        </p>

        {(mutation.isError || targets.isLoadingError) && (
          <p
            role="alert"
            className="text-xs text-destructive"
            aria-live="polite"
          >
            {mutation.isError
              ? "Couldn't save workflow. Please try again."
              : "Couldn't load your services. Please reload the page."}
          </p>
        )}
      </div>

      <DialogFooter>
        <Button
          variant="outline"
          onClick={() => onOpenChange(false)}
          disabled={mutation.isPending}
        >
          Cancel
        </Button>
        <ServiceMenu
          services={targets.services}
          describe={(service) => `Make its playlists on ${service}`}
          onPick={handleSave}
        >
          <Button disabled={!canSave}>
            {mutation.isPending && (
              <Loader2 className="mr-1.5 size-3.5 animate-spin" />
            )}
            Save & open editor
          </Button>
        </ServiceMenu>
      </DialogFooter>
    </ResponsiveDialog>
  );
}
