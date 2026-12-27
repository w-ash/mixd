import { useQueryClient } from "@tanstack/react-query";
import { LayoutTemplate } from "lucide-react";
import { type ReactNode, useState } from "react";
import { useNavigate } from "react-router";

import type {
  ConnectorMetadataSchema,
  WorkflowTemplateSchema,
} from "#/api/generated/model";
import {
  useListWorkflowTemplatesApiV1WorkflowsTemplatesGet,
  useUseWorkflowTemplateApiV1WorkflowsTemplatesTemplateIdUsePost,
} from "#/api/generated/workflows/workflows";
import { EmptyState } from "#/components/shared/EmptyState";
import { NodeTypeBadge } from "#/components/shared/NodeTypeBadge";
import { QueryStates } from "#/components/shared/QueryStates";
import { ServiceMenu } from "#/components/shared/ServiceMenu";
import { BlocksSkeleton } from "#/components/shared/skeletons";
import {
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "#/components/ui/dialog";
import { ResponsiveDialog } from "#/components/ui/responsive-dialog";
import { useServicesWith } from "#/hooks/useConnectors";
import { pluralize } from "#/lib/pluralize";
import { toasts } from "#/lib/toasts";
import { getNodeCategoryName } from "#/lib/workflow-config";
import { writeWorkflowDetail } from "#/lib/workflow-queries";

/** One selectable template card in the gallery list. */
function TemplateCard({
  template,
  services,
  onUse,
  isPending,
}: {
  template: WorkflowTemplateSchema;
  /** Where the template's playlists can go. */
  services: readonly ConnectorMetadataSchema[];
  onUse: (service: ConnectorMetadataSchema | null) => void;
  isPending: boolean;
}) {
  // De-dupe the category badges — a template often has multiple nodes of the
  // same category and we only want one chip per category in the summary.
  const categories = [...new Set(template.node_types.map(getNodeCategoryName))];

  return (
    <ServiceMenu
      services={services}
      describe={(service) => `Make its playlists on ${service}`}
      onPick={onUse}
    >
      <button
        type="button"
        disabled={isPending}
        className="group flex w-full flex-col items-start gap-2 rounded-md border border-border bg-surface px-4 py-3 text-left transition-colors hover:border-primary/50 hover:bg-surface-elevated disabled:pointer-events-none disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
      >
        <div className="flex w-full items-baseline justify-between gap-2">
          <span className="font-display text-sm font-medium text-text group-hover:text-primary">
            {template.name}
          </span>
          <span className="shrink-0 tabular-nums text-xs text-text-muted">
            {pluralize(template.task_count, "task")}
          </span>
        </div>
        {template.description && (
          <p className="line-clamp-2 text-xs text-text-muted">
            {template.description}
          </p>
        )}
        {categories.length > 0 && (
          <div className="flex flex-wrap gap-1">
            {categories.map((c) => (
              <NodeTypeBadge key={c} nodeType={c} />
            ))}
          </div>
        )}
      </button>
    </ServiceMenu>
  );
}

/**
 * "Start from a template" gallery. Lists the built-in, file-backed templates
 * from `GET /workflows/templates`; selecting one instantiates a new
 * user-owned, editable workflow server-side and opens it in the editor.
 */
export function TemplateGalleryDialog({ trigger }: { trigger: ReactNode }) {
  const [open, setOpen] = useState(false);
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const gallery = useListWorkflowTemplatesApiV1WorkflowsTemplatesGet({
    query: { enabled: open },
  });
  // Without them, a template would make its playlist in mixd and say nothing.
  const targets = useServicesWith("playlist_export");

  const useTemplate =
    useUseWorkflowTemplateApiV1WorkflowsTemplatesTemplateIdUsePost({
      mutation: {
        onSuccess: async (res) => {
          if (res.status === 201) {
            await writeWorkflowDetail(
              queryClient,
              res.data.id,
              res.data,
              res.headers,
            );
            setOpen(false);
            toasts.success("Workflow created from template");
            navigate(`/workflows/${res.data.id}/edit`);
          }
        },
        meta: { errorLabel: "Failed to create workflow from template" },
      },
    });

  const templates = gallery.data?.status === 200 ? gallery.data.data : [];

  return (
    <ResponsiveDialog
      open={open}
      onOpenChange={setOpen}
      trigger={trigger}
      className="max-w-lg"
    >
      <DialogHeader>
        <DialogTitle>Start from a template</DialogTitle>
        <DialogDescription>
          Pick a built-in pipeline. It's copied into a new workflow you own and
          can edit freely.
        </DialogDescription>
      </DialogHeader>

      <div className="mt-4 max-h-[60vh] overflow-y-auto">
        <QueryStates
          loading={gallery.isLoading || targets.isLoading}
          isError={gallery.isLoadingError || targets.isLoadingError}
          error={gallery.error ?? targets.error}
          errorHeading="Failed to load templates"
          skeleton={
            <BlocksSkeleton count={4} className="h-20 w-full rounded-md" />
          }
          isEmpty={templates.length === 0}
          empty={
            <EmptyState
              icon={<LayoutTemplate className="size-10" />}
              heading="No templates available"
              description="There are no built-in templates to start from right now."
            />
          }
        >
          <div className="flex flex-col gap-3">
            {templates.map((template) => (
              <TemplateCard
                key={template.id}
                template={template}
                isPending={useTemplate.isPending}
                services={targets.services}
                onUse={(service) =>
                  useTemplate.mutate({
                    templateId: template.id,
                    data: { connector: service?.name ?? null },
                  })
                }
              />
            ))}
          </div>
        </QueryStates>
      </div>
    </ResponsiveDialog>
  );
}
