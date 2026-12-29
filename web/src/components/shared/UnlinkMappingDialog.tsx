import { Link } from "react-router";
import type { ConnectorMappingSchema } from "#/api/generated/model";
import { useUnlinkMappingApiV1TracksTrackIdMappingsMappingIdDelete } from "#/api/generated/tracks/tracks";
import { ConfirmationDialog } from "#/components/shared/ConfirmationDialog";
import { MappingInfoCard } from "#/components/shared/MappingInfoCard";
import { getConnectorLabel } from "#/lib/connector-brand";
import { toasts } from "#/lib/toasts";

interface UnlinkMappingDialogProps {
  trackId: string;
  mapping: ConnectorMappingSchema;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function UnlinkMappingDialog({
  trackId,
  mapping,
  open,
  onOpenChange,
}: UnlinkMappingDialogProps) {
  const unlinkMutation =
    useUnlinkMappingApiV1TracksTrackIdMappingsMappingIdDelete({
      mutation: {
        onSuccess: (response) => {
          const orphanId =
            response.status === 200 ? response.data.orphan_track_id : null;
          toasts.success("Record unlinked", {
            description: orphanId ? (
              <span>
                It is a song of its own now.{" "}
                <Link to={`/library/${orphanId}`} className="underline">
                  View it
                </Link>
              </span>
            ) : (
              "It no longer counts as this song."
            ),
          });
          onOpenChange(false);
        },
        meta: { errorLabel: "Failed to unlink" },
      },
    });

  return (
    <ConfirmationDialog
      open={open}
      onOpenChange={onOpenChange}
      title={`Unlink the ${getConnectorLabel(mapping.connector_name)} record`}
      description="mixd stops counting this record as the song."
      confirmLabel={unlinkMutation.isPending ? "Unlinking..." : "Unlink"}
      destructive
      isPending={unlinkMutation.isPending}
      onConfirm={() =>
        unlinkMutation.mutate({ trackId, mappingId: mapping.mapping_id })
      }
    >
      <MappingInfoCard mapping={mapping} />

      <div className="rounded-md bg-status-error/10 p-3 text-sm text-text-muted">
        <strong className="text-text">You can't undo this.</strong> If the
        record belongs to no other song, it becomes a song of its own in mixd.
      </div>
    </ConfirmationDialog>
  );
}
