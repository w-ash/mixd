import { Music } from "lucide-react";
import { useMemo } from "react";
import { useParams } from "react-router";
import { isNotFound } from "#/api/client";
import { useGetPlaylistApiV1PlaylistsPlaylistIdGet } from "#/api/generated/playlists/playlists";
import { STALE } from "#/api/query-client";
import { PageHeader } from "#/components/layout/PageHeader";
import { AddTracksDialog } from "#/components/playlist/AddTracksDialog";
import { DeletePlaylistDialog } from "#/components/playlist/DeletePlaylistDialog";
import { LinkedServicesSection } from "#/components/playlist/LinkedServicesSection";
import { PlaylistText } from "#/components/playlist/PlaylistText";
import { PlaylistTrackEditor } from "#/components/playlist/PlaylistTrackEditor";
import { RepairUnresolvedBar } from "#/components/playlist/RepairUnresolvedBar";
import { BackLink } from "#/components/shared/BackLink";
import { ConnectorIcon } from "#/components/shared/ConnectorIcon";
import { DetailFallback } from "#/components/shared/DetailFallback";
import { EmptyState } from "#/components/shared/EmptyState";
import { QueryStates } from "#/components/shared/QueryStates";
import {
  DetailHeaderSkeleton,
  ListRowsSkeleton,
} from "#/components/shared/skeletons";
import { usePlaylistEntries } from "#/hooks/usePlaylistEntries";
import { formatDate, formatTotalDuration } from "#/lib/format";
import { pluralize } from "#/lib/pluralize";

/** Column widths of the track table, reused by both skeletons. */
const TRACK_ROW_BARS = [
  "h-5 w-8",
  "h-5 w-56",
  "h-5 w-36",
  "h-5 w-40",
  "h-5 w-12",
];

function PlaylistSkeleton() {
  return (
    <div className="space-y-6">
      <DetailHeaderSkeleton hasActions />
      <ListRowsSkeleton rows={8} bars={TRACK_ROW_BARS} />
    </div>
  );
}

// ─── Main Page ───────────────────────────────────────────────────────────────

export function PlaylistDetail() {
  const { id = "" } = useParams<{ id: string }>();
  // The edits that a page holds belong to its one playlist.
  return <PlaylistPage key={id} playlistId={id} />;
}

function PlaylistPage({ playlistId }: { playlistId: string }) {
  const { data: playlistData, error } =
    useGetPlaylistApiV1PlaylistsPlaylistIdGet(playlistId, {
      query: { staleTime: STALE.MEDIUM },
    });

  const {
    entries,
    query: tracksQuery,
    move,
    remove,
  } = usePlaylistEntries(playlistId);

  // One pass for both derived values: the repair-bar count, and the track ids
  // already in the playlist that drive the "Added" badge in the Add-Tracks
  // modal (re-adding is still allowed; duplicates are intentional).
  const { unresolvedCount, existingTrackIds } = useMemo(() => {
    const ids = new Set<string>();
    let unresolved = 0;
    for (const entry of entries) {
      if (entry.is_resolved === false) unresolved += 1;
      if (typeof entry.track.id === "string") ids.add(entry.track.id);
    }
    return { unresolvedCount: unresolved, existingTrackIds: ids };
  }, [entries]);

  const playlist = playlistData?.status === 200 ? playlistData.data : undefined;
  const back = <BackLink to="/playlists">Playlists</BackLink>;

  if (!playlist || isNotFound(error)) {
    return (
      <DetailFallback
        noun="playlist"
        error={error}
        back={back}
        skeleton={<PlaylistSkeleton />}
      />
    );
  }

  return (
    <div>
      <title>{`${playlist.name} — Mixd`}</title>
      {back}
      <PageHeader
        title={<PlaylistText playlist={playlist} field="name" />}
        description={<PlaylistText playlist={playlist} field="description" />}
        action={
          <>
            <AddTracksDialog
              playlistId={playlist.id}
              existingTrackIds={existingTrackIds}
            />
            <DeletePlaylistDialog playlistId={playlist.id} />
          </>
        }
      />

      <div className="mb-6 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-text-muted">
        <span>
          {pluralize(
            tracksQuery.isSuccess ? entries.length : playlist.track_count,
            "track",
          )}
        </span>
        {entries.length > 0 && (
          <>
            <span aria-hidden="true">&middot;</span>
            <span>
              {formatTotalDuration(
                entries.reduce((sum, e) => sum + (e.track.duration_ms ?? 0), 0),
              )}
            </span>
          </>
        )}
        {playlist.updated_at && (
          <>
            <span aria-hidden="true">&middot;</span>
            <span>Updated {formatDate(playlist.updated_at)}</span>
          </>
        )}
        {playlist.connector_links.length > 0 && (
          <>
            <span aria-hidden="true">&middot;</span>
            <span className="flex items-center gap-2">
              {playlist.connector_links.map((link) => (
                <ConnectorIcon
                  key={link.connector_name}
                  name={link.connector_name}
                />
              ))}
            </span>
          </>
        )}
      </div>

      {/* Linked Services */}
      <LinkedServicesSection playlistId={playlistId} />

      {/* Unresolved tracks — first-class, with bulk repair */}
      <RepairUnresolvedBar playlistId={playlistId} count={unresolvedCount} />

      <QueryStates
        loading={tracksQuery.isLoading}
        isError={tracksQuery.isLoadingError}
        error={tracksQuery.error}
        errorHeading="Failed to load the tracks"
        skeleton={<ListRowsSkeleton rows={5} bars={TRACK_ROW_BARS} />}
        isEmpty={entries.length === 0}
        empty={
          <EmptyState
            icon={<Music className="size-10" />}
            heading="This playlist is empty"
            description="Add tracks with the Add Tracks button, link a connector playlist, or build it with a workflow."
          />
        }
      >
        <PlaylistTrackEditor
          entries={entries}
          onMove={move}
          onRemove={remove}
        />
      </QueryStates>
    </div>
  );
}
