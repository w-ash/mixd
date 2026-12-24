import { Music } from "lucide-react";
import { useMemo } from "react";
import { useParams } from "react-router";

import { isNotFound } from "#/api/client";
import { useGetAlbumDetailApiV1AlbumsAlbumIdGet } from "#/api/generated/albums/albums";
import type { AlbumDetailSchema } from "#/api/generated/model/albumDetailSchema";
import { STALE, whileDetailsPending } from "#/api/query-client";
import { AlbumArtists } from "#/components/album/AlbumArtists";
import { AlbumCover } from "#/components/album/AlbumCover";
import { PageHeader } from "#/components/layout/PageHeader";
import { TrackSelectionBar } from "#/components/library/TrackSelectionBar";
import { TrackTable } from "#/components/library/TrackTable";
import { useTrackDialogs } from "#/components/library/useTrackDialogs";
import { BackLink } from "#/components/shared/BackLink";
import {
  ConnectorMappingsSection,
  MusicBrainzField,
} from "#/components/shared/ConnectorMappingsSection";
import { DetailFallback } from "#/components/shared/DetailFallback";
import {
  DetailField,
  DetailFields,
  DetailSection,
} from "#/components/shared/detail";
import { EmptyState } from "#/components/shared/EmptyState";
import { OutsideLibraryNote } from "#/components/shared/OutsideLibraryNote";
import {
  BlocksSkeleton,
  DetailHeaderSkeleton,
} from "#/components/shared/skeletons";
import { useSelectionSet } from "#/hooks/useSelectionSet";
import { albumPlaces, albumTypeLabel } from "#/lib/album";
import { formatReleaseYear, formatTotalDuration } from "#/lib/format";
import { pluralize } from "#/lib/pluralize";

const COVER_SIZE = "size-40 sm:size-48";

/** What is known of the album. A fact that no service states yet is left out. */
function AlbumFacts({ album }: { album: AlbumDetailSchema }) {
  const type = albumTypeLabel(album);
  const isInLibrary = album.track_count > 0;
  const durations = album.tracks.map(({ track }) => track.duration_ms);
  const length = durations.reduce<number>((sum, ms) => sum + (ms ?? 0), 0);
  const owned = [pluralize(album.track_count, "track")];
  if (length > 0 && !durations.includes(null)) {
    owned.push(formatTotalDuration(length));
  }

  return (
    <DetailFields>
      {type && <DetailField label="Type">{type}</DetailField>}
      {album.release_date && (
        <DetailField label="Released">
          <span className="tabular-nums">
            {formatReleaseYear(album.release_date)}
          </span>
        </DetailField>
      )}
      {isInLibrary && (
        <DetailField label="In your library">
          <span className="tabular-nums">{owned.join(" · ")}</span>
        </DetailField>
      )}
      {album.release_group_mbid && (
        <MusicBrainzField
          entity="release-group"
          mbid={album.release_group_mbid}
        />
      )}
    </DetailFields>
  );
}

function LoadedAlbum({ album }: { album: AlbumDetailSchema }) {
  const tracks = album.tracks.map(({ track }) => track);
  const places = useMemo(() => albumPlaces(album.tracks), [album.tracks]);
  const trackIds = useMemo(
    () => album.tracks.map(({ track }) => track.id),
    [album.tracks],
  );
  const selection = useSelectionSet(trackIds);
  const { actions, dialogs } = useTrackDialogs();

  return (
    <>
      <PageHeader
        art={<AlbumCover album={album} hero className={COVER_SIZE} />}
        title={album.title}
        description={<AlbumArtists album={album} />}
      />
      {tracks.some((track) => track.outside_library) && (
        <OutsideLibraryNote plural />
      )}
      <AlbumFacts album={album} />

      <div className="grid grid-cols-1 gap-4">
        <DetailSection title="Tracks">
          {tracks.length === 0 ? (
            <EmptyState
              icon={<Music className="size-8" />}
              heading="No tracks yet"
              description="No track in your library is on this album."
            />
          ) : (
            <TrackTable
              tracks={tracks}
              places={places}
              selection={selection}
              actions={actions}
            />
          )}
        </DetailSection>

        <ConnectorMappingsSection
          records={album.connector_mappings.map((m) => ({
            ...m,
            identifier: m.connector_album_identifier,
            name: m.title,
          }))}
        />
      </div>
      {dialogs}

      <TrackSelectionBar
        tracks={tracks}
        selection={selection}
        actions={actions}
      />
    </>
  );
}

export function AlbumDetail() {
  const { id } = useParams<{ id: string }>();
  const { data, error } = useGetAlbumDetailApiV1AlbumsAlbumIdGet(id ?? "", {
    query: { staleTime: STALE.SLOW, refetchInterval: whileDetailsPending },
  });

  const album = data?.status === 200 ? data.data : undefined;
  const back = <BackLink to="/albums">Albums</BackLink>;

  if (!album || isNotFound(error)) {
    return (
      <DetailFallback
        noun="album"
        error={error}
        back={back}
        skeleton={
          <>
            <DetailHeaderSkeleton art={COVER_SIZE} subtitleWidth="w-48" />
            <BlocksSkeleton count={1} className="mb-6 h-10 w-80" />
            <BlocksSkeleton count={1} className="h-96 w-full rounded-lg" />
          </>
        }
      />
    );
  }

  return (
    <div>
      <title>{`${album.title} — Mixd`}</title>
      {back}
      {/* Keyed, so a selection does not follow the user to another album. */}
      <LoadedAlbum key={album.id} album={album} />
    </div>
  );
}
