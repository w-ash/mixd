import { useState } from "react";
import type {
  ConnectorMappingSchema,
  LibraryTrackSchema,
} from "#/api/generated/model";
import { useRelinkMappingApiV1TracksTrackIdMappingsMappingIdPatch } from "#/api/generated/tracks/tracks";
import { CommandSearchList } from "#/components/shared/CommandSearchList";
import { ConnectorIcons } from "#/components/shared/ConnectorIcon";
import { MappingInfoCard } from "#/components/shared/MappingInfoCard";
import { Button } from "#/components/ui/button";
import {
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "#/components/ui/dialog";
import { ResponsiveDialog } from "#/components/ui/responsive-dialog";
import { getConnectorLabel } from "#/lib/connector-brand";
import { formatArtists } from "#/lib/format";
import { toasts } from "#/lib/toasts";

interface RelinkMappingDialogProps {
  trackId: string;
  mapping: ConnectorMappingSchema;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function RelinkMappingDialog({
  trackId,
  mapping,
  open,
  onOpenChange,
}: RelinkMappingDialogProps) {
  const [selectedTarget, setSelectedTarget] =
    useState<LibraryTrackSchema | null>(null);

  const relinkMutation =
    useRelinkMappingApiV1TracksTrackIdMappingsMappingIdPatch({
      mutation: {
        onSuccess: () => {
          toasts.success("Record moved", {
            description: `It belongs to "${selectedTarget?.title}" now.`,
          });
          onOpenChange(false);
        },
        meta: { errorLabel: "Failed to move the record" },
      },
    });

  const handleConfirm = () => {
    if (!selectedTarget) return;
    relinkMutation.mutate({
      trackId,
      mappingId: mapping.mapping_id,
      data: { new_track_id: selectedTarget.id },
    });
  };

  const handleOpenChange = (next: boolean) => {
    onOpenChange(next);
    if (!next) setSelectedTarget(null);
  };

  return (
    <ResponsiveDialog
      open={open}
      onOpenChange={handleOpenChange}
      className="sm:max-w-lg"
    >
      <DialogHeader>
        <DialogTitle>Move to another song</DialogTitle>
        <DialogDescription>
          Choose the song in your library that this{" "}
          {getConnectorLabel(mapping.connector_name)} record belongs to. Later
          imports keep your choice.
        </DialogDescription>
      </DialogHeader>

      <MappingInfoCard mapping={mapping} />

      {!selectedTarget ? (
        <CommandSearchList
          onSelect={setSelectedTarget}
          excludeTrackId={trackId}
          placeholder="Search for the other song…"
        />
      ) : (
        <div className="space-y-4">
          <div className="rounded-lg border border-primary/40 bg-primary/5 p-4">
            <p className="mb-1 text-xs font-medium uppercase tracking-wider text-text-faint">
              Move to
            </p>
            <p className="font-medium text-text">{selectedTarget.title}</p>
            <p className="text-sm text-text-muted">
              {formatArtists(selectedTarget.artists)}
            </p>
            {selectedTarget.album && (
              <p className="text-xs text-text-faint">{selectedTarget.album}</p>
            )}
            <ConnectorIcons
              names={selectedTarget.connector_names}
              className="mt-2"
            />
          </div>

          <div className="flex gap-2">
            <Button
              variant="outline"
              size="sm"
              className="flex-1"
              onClick={() => setSelectedTarget(null)}
            >
              Back to search
            </Button>
            <Button
              size="sm"
              className="flex-1"
              onClick={handleConfirm}
              disabled={relinkMutation.isPending}
            >
              {relinkMutation.isPending ? "Moving…" : "Move"}
            </Button>
          </div>
        </div>
      )}
    </ResponsiveDialog>
  );
}
