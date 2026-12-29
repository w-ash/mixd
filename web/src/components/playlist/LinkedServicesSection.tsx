import { useQueryClient } from "@tanstack/react-query";
import { ArrowLeftRight, Loader2, RefreshCw, Unlink } from "lucide-react";
import { useEffect, useState } from "react";
import { invalidateTags } from "#/api/cache-tags";
import type { PlaylistLinkSchema } from "#/api/generated/model";
import {
  useDeletePlaylistLinkApiV1PlaylistsPlaylistIdLinksLinkIdDelete,
  useListPlaylistLinksApiV1PlaylistsPlaylistIdLinksGet,
  useUpdatePlaylistLinkApiV1PlaylistsPlaylistIdLinksLinkIdPatch,
} from "#/api/generated/playlists/playlists";
import { ConnectorListItem } from "#/components/shared/ConnectorListItem";
import { OperationProgress } from "#/components/shared/OperationProgress";
import { PlaylistPlace } from "#/components/shared/PlaylistPlace";
import { SectionHeader } from "#/components/shared/SectionHeader";
import {
  StatusIndicator,
  syncStatusVariant,
} from "#/components/shared/StatusIndicator";
import { SyncConfirmationDialog } from "#/components/shared/SyncConfirmationDialog";
import { UnmatchedBadge } from "#/components/shared/UnmatchedBadge";
import { Button } from "#/components/ui/button";
import { Skeleton } from "#/components/ui/skeleton";
import { Hint } from "#/components/ui/tooltip";
import { useConnectors } from "#/hooks/useConnectors";
import { useOperationProgress } from "#/hooks/useOperationProgress";
import { getConnectorLabel } from "#/lib/connector-brand";
import { canPushTo } from "#/lib/connectors";
import { formatRelativeTime } from "#/lib/format";
import type { SyncDirection } from "#/lib/sync-direction";
import { formatSyncResults, getSyncStatusConfig } from "#/lib/sync-status";
import { toasts } from "#/lib/toasts";
import { LinkPlaylistDialog } from "./LinkPlaylistDialog";

/** Which side a link copies from. A click switches it, where mixd can push. */
function LinkDirection({
  link,
  canPush,
  disabled,
  onSwitch,
}: {
  link: PlaylistLinkSchema;
  canPush: boolean;
  disabled: boolean;
  onSwitch: (direction: SyncDirection) => void;
}) {
  const service = getConnectorLabel(link.connector_name);
  const isPush = link.sync_direction === "push";
  const label = isPush ? `Mixd → ${service}` : `${service} → Mixd`;
  if (!canPush) {
    return (
      <span className="whitespace-nowrap text-[11px] text-text-muted">
        {label}
      </span>
    );
  }

  const other = isPush ? "pull" : "push";
  return (
    <Hint text={`Click to switch to ${other}`}>
      <button
        type="button"
        className="flex items-center gap-1 rounded px-1.5 py-0.5 text-xs text-text-muted transition-colors hover:bg-surface-elevated hover:text-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/50"
        disabled={disabled}
        onClick={() => onSwitch(other)}
      >
        <ArrowLeftRight className="size-3 shrink-0" />
        <span className="whitespace-nowrap text-[11px]">{label}</span>
      </button>
    </Hint>
  );
}

export function LinkedServicesSection({ playlistId }: { playlistId: string }) {
  const queryClient = useQueryClient();
  const [syncOperationId, setSyncOperationId] = useState<string | null>(null);
  const [syncDialogLink, setSyncDialogLink] =
    useState<PlaylistLinkSchema | null>(null);

  const { progress: syncProgress, isActive: isSyncing } =
    useOperationProgress(syncOperationId);

  // Clear stale operation ID once the operation finishes
  useEffect(() => {
    if (
      syncProgress?.status === "completed" ||
      syncProgress?.status === "failed"
    ) {
      setSyncOperationId(null);
    }
  }, [syncProgress?.status]);

  const { data: linksData, isLoading } =
    useListPlaylistLinksApiV1PlaylistsPlaylistIdLinksGet(playlistId);

  const { connectors } = useConnectors();
  const canPush = (link: PlaylistLinkSchema) =>
    canPushTo(connectors.find((c) => c.name === link.connector_name));

  const links: PlaylistLinkSchema[] =
    linksData?.status === 200 ? linksData.data : [];

  const deleteLinkMutation =
    useDeletePlaylistLinkApiV1PlaylistsPlaylistIdLinksLinkIdDelete({
      mutation: {
        onSuccess: () => toasts.success("Playlist unlinked"),
        meta: { errorLabel: "Failed to unlink" },
      },
    });

  const updateLinkMutation =
    useUpdatePlaylistLinkApiV1PlaylistsPlaylistIdLinksLinkIdPatch({
      mutation: { meta: { errorLabel: "Failed to update direction" } },
    });

  if (isLoading) {
    return (
      <div className="space-y-2">
        <Skeleton className="h-5 w-32" />
        <Skeleton className="h-12 w-full" />
      </div>
    );
  }

  return (
    <section className="mb-8">
      <div className="mb-3 flex items-center justify-between">
        <SectionHeader title="Linked Services" />
        <LinkPlaylistDialog playlistId={playlistId} />
      </div>

      {syncProgress && (
        <OperationProgress progress={syncProgress} className="mb-3" />
      )}

      {links.length === 0 ? (
        <div className="rounded-md border-l-2 border-border bg-surface-inset px-4 py-3">
          <p className="font-body text-sm text-text-muted">
            No services linked. Link an external playlist to enable syncing.
          </p>
        </div>
      ) : (
        <div className="space-y-2">
          {links.map((link) => {
            const syncResults = formatSyncResults(
              link.last_sync_tracks_added,
              link.last_sync_tracks_removed,
            );

            return (
              <ConnectorListItem
                key={link.id}
                connectorName={link.connector_name}
                actions={
                  <>
                    <Button
                      variant="ghost"
                      size="sm"
                      className="h-7 px-2 text-xs text-text-muted hover:text-text"
                      disabled={isSyncing || link.sync_status === "syncing"}
                      onClick={() => setSyncDialogLink(link)}
                    >
                      {link.sync_status === "syncing" || isSyncing ? (
                        <Loader2 className="mr-1 size-3 animate-spin" />
                      ) : (
                        <RefreshCw className="mr-1 size-3" />
                      )}
                      Sync
                    </Button>
                    <Hint text="Removes the sync link. Your external playlist is unchanged.">
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-7 px-2 text-xs text-text-muted hover:text-destructive"
                        disabled={deleteLinkMutation.isPending}
                        onClick={() =>
                          deleteLinkMutation.mutate({
                            playlistId,
                            linkId: link.id,
                          })
                        }
                      >
                        <Unlink className="mr-1 size-3" />
                        Remove link
                      </Button>
                    </Hint>
                  </>
                }
              >
                {/* Playlist name + direction + status */}
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <span className="truncate font-body text-sm text-text-muted">
                    {link.connector_playlist_name ??
                      link.connector_playlist_identifier}
                  </span>
                  <LinkDirection
                    link={link}
                    canPush={canPush(link)}
                    disabled={updateLinkMutation.isPending}
                    onSwitch={(sync_direction) =>
                      updateLinkMutation.mutate({
                        playlistId,
                        linkId: link.id,
                        data: { sync_direction },
                      })
                    }
                  />
                  {link.sync_status === "never_synced" ? (
                    // "Never synced" is an absence, not a status — muted text,
                    // no icon. Icon+color+text is reserved for synced/syncing/error.
                    <span className="font-body text-xs text-text-muted">
                      Never synced
                    </span>
                  ) : (
                    <StatusIndicator
                      variant={syncStatusVariant(link.sync_status)}
                      label={getSyncStatusConfig(link.sync_status).label}
                      detail={
                        link.sync_status === "error"
                          ? (link.last_sync_error ?? undefined)
                          : (syncResults ??
                            (link.last_synced
                              ? formatRelativeTime(link.last_synced)
                              : undefined))
                      }
                    />
                  )}
                  <UnmatchedBadge count={link.last_sync_tracks_unmatched} />
                </div>
                <PlaylistPlace
                  service={link.connector_name}
                  url={link.open_url}
                  hint={link.open_hint}
                  className="mt-1 text-xs"
                />
              </ConnectorListItem>
            );
          })}
        </div>
      )}

      {syncDialogLink && (
        <SyncConfirmationDialog
          open
          onOpenChange={(open) => !open && setSyncDialogLink(null)}
          playlistId={playlistId}
          linkId={syncDialogLink.id}
          connectorName={syncDialogLink.connector_name}
          canPush={canPush(syncDialogLink)}
          playlistName={
            syncDialogLink.connector_playlist_name ??
            syncDialogLink.connector_playlist_identifier
          }
          currentDirection={syncDialogLink.sync_direction}
          onStarted={(operationId) => {
            setSyncOperationId(operationId);
            // The start route is deliberately untagged; this reflects the
            // link's new "syncing" state until the terminal frame lands.
            void invalidateTags(queryClient, ["playlists"]);
            setSyncDialogLink(null);
          }}
        />
      )}
    </section>
  );
}
