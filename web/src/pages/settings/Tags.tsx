import {
  GitMerge,
  Pencil,
  Sparkles,
  Tag as TagIcon,
  Trash2,
} from "lucide-react";
import { memo, useCallback, useDeferredValue, useState } from "react";
import type {
  HTTPValidationError,
  TagOperationResult,
  TagSummarySchema,
} from "#/api/generated/model";
import {
  useDeleteTagApiV1TagsTagDelete,
  useListTagsApiV1TagsGet,
  useMergeTagsApiV1TagsMergePost,
  useRenameTagApiV1TagsTagPatch,
} from "#/api/generated/tags/tags";
import { PageHeader } from "#/components/layout/PageHeader";
import { BulkApplyAssignmentsDialog } from "#/components/shared/BulkApplyAssignmentsDialog";
import { ConfirmationDialog } from "#/components/shared/ConfirmationDialog";
import { EmptyState } from "#/components/shared/EmptyState";
import { QueryStates } from "#/components/shared/QueryStates";
import { ResponsiveTable } from "#/components/shared/ResponsiveTable";
import { SearchInput } from "#/components/shared/SearchInput";
import { ListRowsSkeleton } from "#/components/shared/skeletons";
import { TableCard } from "#/components/shared/TableCard";
import { Button } from "#/components/ui/button";
import { IconButton } from "#/components/ui/icon-button";
import { Input } from "#/components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "#/components/ui/table";
import { useAnnounce } from "#/hooks/useAnnounce";
import { formatDate } from "#/lib/format";
import { pluralSuffix } from "#/lib/pluralize";
import { toasts } from "#/lib/toasts";

type DialogMode = "rename" | "merge" | "delete";

interface ActiveDialog {
  mode: DialogMode;
  tag: TagSummarySchema;
}

interface TagDialogConfig {
  title: string;
  description: string;
  confirmLabel: string;
  destructive?: boolean;
  isPending: boolean;
  disabled?: boolean;
  onConfirm: () => void;
  input?: { placeholder: string; ariaLabel: string };
}

interface TagRowProps {
  tag: TagSummarySchema;
  onAction: (mode: DialogMode, tag: TagSummarySchema) => void;
}

/** Memoized: the list is long, and the page renders on every typed letter. */
const TagRowActions = memo(function TagRowActions({
  tag,
  onAction,
}: TagRowProps) {
  return (
    // Gaps of 12 px keep the 44 px tap areas from overlapping.
    <div className="flex items-center gap-3">
      <IconButton
        label={`Rename ${tag.tag}`}
        onClick={() => onAction("rename", tag)}
      >
        <Pencil className="size-3.5" />
      </IconButton>
      <IconButton
        label={`Merge ${tag.tag} into another tag`}
        onClick={() => onAction("merge", tag)}
      >
        <GitMerge className="size-3.5" />
      </IconButton>
      <IconButton
        label={`Delete ${tag.tag}`}
        onClick={() => onAction("delete", tag)}
      >
        <Trash2 className="size-3.5" />
      </IconButton>
    </div>
  );
});

function TagCard({ tag, onAction }: TagRowProps) {
  return (
    <TableCard trailing={<TagRowActions tag={tag} onAction={onAction} />}>
      <p className="truncate font-mono text-sm text-text">{tag.tag}</p>
      <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-xs text-text-muted">
        {tag.namespace && <span>ns: {tag.namespace}</span>}
        <span className="tabular-nums">
          {tag.track_count} track{pluralSuffix(tag.track_count)}
        </span>
        {tag.last_used_at && (
          <span>Last used {formatDate(tag.last_used_at)}</span>
        )}
      </div>
    </TableCard>
  );
}

export function Tags() {
  const announce = useAnnounce();
  const [search, setSearch] = useState("");
  const [activeDialog, setActiveDialog] = useState<ActiveDialog | null>(null);
  const [targetInput, setTargetInput] = useState("");
  const [bulkApplyOpen, setBulkApplyOpen] = useState(false);

  const deferredSearch = useDeferredValue(search);
  const trimmedSearch = deferredSearch.trim();

  const { data, isPending, isLoadingError } = useListTagsApiV1TagsGet({
    q: trimmedSearch || undefined,
    limit: 500,
  });
  const tags = data?.status === 200 ? data.data : [];

  const closeDialog = () => {
    setActiveDialog(null);
    setTargetInput("");
  };

  const openDialog = useCallback((mode: DialogMode, tag: TagSummarySchema) => {
    if (mode === "rename") setTargetInput(tag.tag);
    else if (mode === "merge") setTargetInput("");
    setActiveDialog({ mode, tag });
  }, []);

  const renameMutation = useRenameTagApiV1TagsTagPatch();
  const deleteMutation = useDeleteTagApiV1TagsTagDelete();
  const mergeMutation = useMergeTagsApiV1TagsMergePost();

  // Tag-management mutations all share the same response envelope shape
  // (200 → TagOperationResult, 422 → HTTPValidationError) and the same
  // success-flow obligations (toast, invalidate, close). The factory keeps
  // each handler down to "what's different": label + success template.
  const tagMutationCallbacks = (
    successMessage: (count: number) => string,
    errorLabel: string,
  ) => ({
    onSuccess: (resp: {
      status: number;
      data: TagOperationResult | HTTPValidationError;
    }) => {
      if (resp.status !== 200) {
        toasts.error(errorLabel, resp.data);
        return;
      }
      toasts.success(
        successMessage((resp.data as TagOperationResult).affected_count),
      );
      closeDialog();
    },
    onError: (err: unknown) => toasts.error(errorLabel, err),
  });

  const handleRename = () => {
    if (activeDialog?.mode !== "rename") return;
    const newTag = targetInput.trim();
    if (!newTag) return;
    const sourceTag = activeDialog.tag.tag;
    renameMutation.mutate(
      { tag: sourceTag, data: { new_tag: newTag } },
      tagMutationCallbacks(
        (count) =>
          `Renamed "${sourceTag}" → "${newTag}" across ${count} tracks`,
        "Rename failed",
      ),
    );
  };

  const handleMerge = () => {
    if (activeDialog?.mode !== "merge") return;
    const target = targetInput.trim();
    if (!target) return;
    const sourceTag = activeDialog.tag.tag;
    mergeMutation.mutate(
      { data: { source: sourceTag, target } },
      tagMutationCallbacks(
        (count) =>
          `Merged "${sourceTag}" into "${target}" across ${count} tracks`,
        "Merge failed",
      ),
    );
  };

  const handleDelete = () => {
    if (activeDialog?.mode !== "delete") return;
    const sourceTag = activeDialog.tag.tag;
    deleteMutation.mutate(
      { tag: sourceTag },
      tagMutationCallbacks(
        (count) => `Deleted "${sourceTag}" from ${count} tracks`,
        "Delete failed",
      ),
    );
  };

  // One dialog, mode-keyed. Copy per mode must stay byte-identical — the tests
  // assert the exact description text and its track/tracks pluralization.
  const activeConfig: TagDialogConfig | null = (() => {
    if (!activeDialog) return null;
    const { mode, tag } = activeDialog;
    const count = tag.track_count;
    const trackWord = count === 1 ? "track" : "tracks";
    switch (mode) {
      case "rename":
        return {
          title: "Rename tag",
          description: `"${tag.tag}" appears on ${count} ${trackWord}. The new name will replace it everywhere.`,
          confirmLabel: `Rename across ${count} tracks`,
          isPending: renameMutation.isPending,
          disabled: !targetInput.trim(),
          onConfirm: handleRename,
          input: { placeholder: "mood:ambient", ariaLabel: "New tag name" },
        };
      case "merge":
        return {
          title: "Merge into another tag",
          description: `Every track currently tagged "${tag.tag}" will be moved to the target tag. Tracks already on the target stay as-is.`,
          confirmLabel: `Merge ${count} tracks`,
          isPending: mergeMutation.isPending,
          disabled: !targetInput.trim(),
          onConfirm: handleMerge,
          input: {
            placeholder: "Target tag (e.g. context:workout)",
            ariaLabel: "Target tag",
          },
        };
      case "delete":
        return {
          title: "Delete tag",
          description: `Removes "${tag.tag}" from ${count} ${trackWord} and clears its history. This can't be undone.`,
          confirmLabel: `Delete from ${count} tracks`,
          destructive: true,
          isPending: deleteMutation.isPending,
          onConfirm: handleDelete,
        };
    }
  })();

  return (
    <div>
      <title>Tags — Mixd</title>
      <PageHeader
        title="Tags"
        description="Maintain your tag taxonomy. Rename, merge, or delete tags across every track that carries them."
        action={
          <Button
            variant="outline"
            size="sm"
            onClick={() => setBulkApplyOpen(true)}
          >
            <Sparkles className="size-3.5" aria-hidden />
            Apply all assignments
          </Button>
        }
      />

      <BulkApplyAssignmentsDialog
        open={bulkApplyOpen}
        onOpenChange={setBulkApplyOpen}
      />

      <div className="mb-6 max-w-sm">
        <SearchInput
          placeholder="Filter tags…"
          value={search}
          onChange={setSearch}
          aria-label="Filter tags"
        />
      </div>

      <QueryStates
        loading={isPending}
        isError={isLoadingError}
        errorHeading="Couldn't load tags"
        errorDescription="Refresh the page or check your connection."
        skeleton={
          <ListRowsSkeleton
            rows={6}
            variant="card"
            bars={["h-4 w-32", "h-3 w-20", "ml-auto h-3 w-16", "h-7 w-24"]}
          />
        }
        isEmpty={tags.length === 0}
        empty={
          <EmptyState
            icon={<TagIcon className="size-8" aria-hidden />}
            heading={
              trimmedSearch
                ? `No tags matching "${trimmedSearch}"`
                : "No tags yet"
            }
            description={
              trimmedSearch
                ? "Try a different search."
                : "Tag tracks from the Library or a Track Detail page to start building your taxonomy."
            }
          />
        }
      >
        <ResponsiveTable
          cards={
            <div className="flex flex-col gap-2">
              {tags.map((tag) => (
                <TagCard key={tag.tag} tag={tag} onAction={openDialog} />
              ))}
            </div>
          }
          table={
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Tag</TableHead>
                  <TableHead>Namespace</TableHead>
                  <TableHead className="text-right">Tracks</TableHead>
                  <TableHead>Last used</TableHead>
                  <TableHead className="text-right">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {tags.map((tag) => (
                  <TableRow key={tag.tag}>
                    <TableCell className="font-mono text-sm text-text">
                      {tag.tag}
                    </TableCell>
                    <TableCell className="font-mono text-xs text-text-muted">
                      {tag.namespace ?? "—"}
                    </TableCell>
                    <TableCell className="text-right font-mono text-sm text-text">
                      {tag.track_count}
                    </TableCell>
                    <TableCell className="font-mono text-xs text-text-muted">
                      {formatDate(tag.last_used_at)}
                    </TableCell>
                    <TableCell className="text-right">
                      <div className="flex justify-end">
                        <TagRowActions tag={tag} onAction={openDialog} />
                      </div>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          }
        />
      </QueryStates>

      {/* Tag action dialog — one instance, mode-keyed off activeDialog */}
      <ConfirmationDialog
        open={activeDialog !== null}
        onOpenChange={(open) => !open && closeDialog()}
        title={activeConfig?.title ?? ""}
        description={activeConfig?.description}
        confirmLabel={activeConfig?.confirmLabel ?? ""}
        destructive={activeConfig?.destructive}
        isPending={activeConfig?.isPending}
        disabled={activeConfig?.disabled}
        onConfirm={() => {
          announce("Updating tags…");
          activeConfig?.onConfirm();
        }}
      >
        {activeConfig?.input && (
          <Input
            autoFocus
            value={targetInput}
            onChange={(e) => setTargetInput(e.target.value)}
            placeholder={activeConfig.input.placeholder}
            aria-label={activeConfig.input.ariaLabel}
          />
        )}
      </ConfirmationDialog>
    </div>
  );
}
