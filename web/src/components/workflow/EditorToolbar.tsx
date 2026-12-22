/**
 * Editor toolbar with save, undo/redo, auto-layout, and workflow metadata.
 *
 * Save flow: serialize store → POST (new) or PATCH (edit) → update store state.
 * Keyboard shortcuts registered via useEffect in WorkflowEditor.
 */

import { useQueryClient } from "@tanstack/react-query";
import { useReactFlow } from "@xyflow/react";
import {
  ArrowLeft,
  Clock,
  Download,
  Eye,
  LayoutGrid,
  Loader2,
  type LucideIcon,
  Maximize2,
  Play,
  Redo2,
  Save,
  Trash2,
  Undo2,
  Upload,
} from "lucide-react";
import { type ComponentProps, useCallback, useEffect, useRef } from "react";
import { useNavigate } from "react-router";
import {
  useCreateWorkflowApiV1WorkflowsPost,
  useUpdateWorkflowApiV1WorkflowsWorkflowIdPatch,
} from "#/api/generated/workflows/workflows";
import { Button } from "#/components/ui/button";
import { DialogHeader, DialogTitle } from "#/components/ui/dialog";
import { IconButton } from "#/components/ui/icon-button";
import { ResponsiveDialog } from "#/components/ui/responsive-dialog";
import { Hint } from "#/components/ui/tooltip";
import { VersionHistory } from "#/components/workflow/VersionHistory";
import { useWorkflowExecution } from "#/hooks/useWorkflowExecution";
import { useWorkflowImport } from "#/hooks/useWorkflowImport";
import { toasts } from "#/lib/toasts";
import { cn } from "#/lib/utils";
import { FIT_VIEW } from "#/lib/workflow-config";
import { downloadWorkflowDef } from "#/lib/workflow-file";
import { writeWorkflowDetail } from "#/lib/workflow-queries";
import { useEditorStore } from "#/stores/editor-store";

interface ToolbarButtonProps extends ComponentProps<typeof Button> {
  Icon: LucideIcon;
  label: string;
  /** Says more than the label. */
  tooltip?: string;
}

/** A labelled action. Where the toolbar is narrow, only its icon shows. */
function ToolbarButton({ Icon, label, tooltip, ...props }: ToolbarButtonProps) {
  return (
    <Hint text={tooltip ?? label}>
      <Button
        variant="ghost"
        size="sm"
        className="gap-1.5"
        // A tooltip that only repeats the name is no description.
        aria-description={tooltip}
        aria-describedby={undefined}
        {...props}
      >
        <Icon className={cn("size-3.5", Icon === Loader2 && "animate-spin")} />
        <span className="text-xs @max-4xl/toolbar:sr-only">{label}</span>
      </Button>
    </Hint>
  );
}

function ToolbarDivider() {
  return <div className="mx-1 h-5 w-px shrink-0 bg-border" />;
}

export function EditorToolbar() {
  const navigate = useNavigate();
  const { fitView } = useReactFlow();

  const workflowId = useEditorStore((s) => s.workflowId);
  const workflowName = useEditorStore((s) => s.workflowName);
  const isDirty = useEditorStore((s) => s.isDirty);
  const setName = useEditorStore((s) => s.setName);
  const toWorkflowDef = useEditorStore((s) => s.toWorkflowDef);
  const resetDirty = useEditorStore((s) => s.resetDirty);
  const undo = useEditorStore((s) => s.undo);
  const redo = useEditorStore((s) => s.redo);
  const canUndo = useEditorStore((s) => s.past.length > 0);
  const canRedo = useEditorStore((s) => s.future.length > 0);
  const removeSelected = useEditorStore((s) => s.removeSelected);
  const arrange = useEditorStore((s) => s.arrange);
  const hasNodes = useEditorStore((s) => s.nodes.length > 0);

  const nameInputRef = useRef<HTMLInputElement>(null);
  const importer = useWorkflowImport();
  const queryClient = useQueryClient();

  const createMutation = useCreateWorkflowApiV1WorkflowsPost({
    mutation: { meta: { errorLabel: "Failed to save workflow" } },
  });
  const updateMutation = useUpdateWorkflowApiV1WorkflowsWorkflowIdPatch({
    mutation: { meta: { errorLabel: "Failed to save workflow" } },
  });
  const isSaving = createMutation.isPending || updateMutation.isPending;

  const { mutate: createWorkflow } = createMutation;
  const { mutate: updateWorkflow } = updateMutation;

  // Run executes the *saved* workflow (real side effects) via the same context
  // hook the workflow list uses, so progress survives navigation. The button is
  // only shown when workflowId !== null; the empty-string fallback keeps the
  // hook call unconditional (execute() is never invoked without a real id).
  const { isExecuting, execute: runWorkflow } = useWorkflowExecution(
    workflowId ?? "",
  );

  const handleSave = useCallback(() => {
    const def = toWorkflowDef();

    if (workflowId === null) {
      createWorkflow(
        { data: { definition: def } },
        {
          onSuccess: async (res) => {
            if (res.status === 201) {
              const newId = res.data.id;
              // Seed the cache before navigating so the destination renders the
              // workflow we just saved rather than fetching it back.
              await writeWorkflowDetail(
                queryClient,
                newId,
                res.data,
                res.headers,
              );
              resetDirty();
              toasts.success("Workflow created");
              navigate(`/workflows/${newId}/edit`, { replace: true });
            }
          },
        },
      );
    } else {
      updateWorkflow(
        { workflowId, data: { definition: def } },
        {
          onSuccess: async (res) => {
            if (res.status === 200) {
              await writeWorkflowDetail(
                queryClient,
                workflowId,
                res.data,
                res.headers,
              );
            }
            resetDirty();
            toasts.success("Workflow saved");
          },
        },
      );
    }
  }, [
    toWorkflowDef,
    workflowId,
    createWorkflow,
    updateWorkflow,
    resetDirty,
    navigate,
    queryClient,
  ]);

  // Listen for keyboard shortcut save trigger
  useEffect(() => {
    const handler = () => handleSave();
    window.addEventListener("workflow:save", handler);
    return () => window.removeEventListener("workflow:save", handler);
  }, [handleSave]);

  const handleExport = useCallback(() => {
    downloadWorkflowDef(toWorkflowDef());
  }, [toWorkflowDef]);

  const handleBack = useCallback(() => {
    if (workflowId) {
      navigate(`/workflows/${workflowId}`);
    } else {
      navigate("/workflows");
    }
  }, [workflowId, navigate]);

  return (
    <div className="@container/toolbar border-b border-border bg-surface-sunken">
      <div className="flex min-h-12 flex-wrap items-center gap-1 px-3">
        <IconButton label="Back" onClick={handleBack}>
          <ArrowLeft />
        </IconButton>

        {/* Workflow name — inline editable */}
        <input
          ref={nameInputRef}
          value={workflowName}
          onChange={(e) => setName(e.target.value)}
          className="mx-2 h-7 min-w-24 max-w-[200px] flex-1 truncate rounded border border-transparent bg-transparent px-1.5 font-display text-sm text-text outline-none transition-colors hover:border-border focus:border-ring focus:ring-1 focus:ring-ring/50"
          aria-label="Workflow name"
        />

        {/* Save indicator dot */}
        {isDirty && (
          <span
            className="size-1.5 rounded-full bg-primary"
            title="Unsaved changes"
          />
        )}

        <ToolbarDivider />

        <ToolbarButton
          Icon={Save}
          label={isSaving ? "Saving..." : "Save"}
          onClick={handleSave}
          disabled={isSaving || (!isDirty && workflowId !== null)}
        />

        {/* PreviewPanel listens for this event */}
        <ToolbarButton
          Icon={Eye}
          label="Preview"
          onClick={() =>
            window.dispatchEvent(new CustomEvent("workflow:preview"))
          }
          disabled={!hasNodes}
        />

        <ToolbarButton
          Icon={Download}
          label="Export"
          aria-label="Export workflow"
          tooltip="Export workflow as JSON"
          onClick={handleExport}
          disabled={!hasNodes}
        />

        {/* Loads a .json file as an unsaved draft; Save creates it. */}
        <ToolbarButton
          Icon={Upload}
          label="Import"
          aria-label="Import workflow"
          tooltip="Import a workflow from a JSON file"
          onClick={importer.open}
        />
        <input ref={importer.inputRef} {...importer.inputProps} />

        {/* Run — only for saved workflows; executes the persisted definition.
            Disabled while dirty so it never silently runs the stale saved version
            behind the user's unsaved canvas edits (Preview honors the canvas). */}
        {workflowId !== null && (
          <ToolbarButton
            Icon={isExecuting ? Loader2 : Play}
            label={isExecuting ? "Running..." : "Run"}
            tooltip={
              isDirty ? "Save your changes to run the workflow" : undefined
            }
            onClick={runWorkflow}
            disabled={isExecuting || isDirty}
          />
        )}

        {/* Version History — only for saved workflows */}
        {workflowId !== null && (
          <ResponsiveDialog
            className="max-w-md"
            trigger={
              <ToolbarButton
                Icon={Clock}
                label="History"
                tooltip="Version history"
              />
            }
          >
            <DialogHeader>
              <DialogTitle>Version History</DialogTitle>
            </DialogHeader>
            <div className="max-h-96 overflow-y-auto">
              <VersionHistory workflowId={workflowId} />
            </div>
          </ResponsiveDialog>
        )}

        <div className="ml-auto flex items-center gap-1">
          <IconButton
            label="Undo"
            tooltip="Ctrl+Z"
            onClick={undo}
            disabled={!canUndo}
          >
            <Undo2 className="size-3.5" />
          </IconButton>
          <IconButton
            label="Redo"
            tooltip="Ctrl+Shift+Z"
            onClick={redo}
            disabled={!canRedo}
          >
            <Redo2 className="size-3.5" />
          </IconButton>

          <ToolbarDivider />

          <IconButton label="Auto layout" onClick={arrange}>
            <LayoutGrid className="size-3.5" />
          </IconButton>
          <IconButton
            label="Zoom to fit"
            onClick={() => fitView({ ...FIT_VIEW, duration: 300 })}
          >
            <Maximize2 className="size-3.5" />
          </IconButton>
          <IconButton label="Delete selected" onClick={removeSelected}>
            <Trash2 className="size-3.5" />
          </IconButton>
        </div>
      </div>
    </div>
  );
}
