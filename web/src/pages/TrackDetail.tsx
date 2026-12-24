import { ListPlus } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router";
import { isNotFound } from "#/api/client";
import { useGetTrackDetailApiV1TracksTrackIdGet } from "#/api/generated/tracks/tracks";
import { PageHeader } from "#/components/layout/PageHeader";
import { TrackPlaysSection } from "#/components/plays/TrackPlaysSection";
import { AddToPlaylistDialog } from "#/components/shared/AddToPlaylistDialog";
import { AlbumLink } from "#/components/shared/AlbumLink";
import { ArtistCredits } from "#/components/shared/ArtistCredits";
import { BackLink } from "#/components/shared/BackLink";
import { DetailFallback } from "#/components/shared/DetailFallback";
import {
  DetailField,
  DetailFields,
  DetailSection,
} from "#/components/shared/detail";
import { MergeTrackDialog } from "#/components/shared/MergeTrackDialog";
import { OutsideLibraryNote } from "#/components/shared/OutsideLibraryNote";
import { PreferenceToggle } from "#/components/shared/PreferenceToggle";
import { DetailSkeleton } from "#/components/shared/skeletons";
import { TagEditor } from "#/components/shared/TagEditor";
import { MappingList } from "#/components/track/MappingList";
import { Badge } from "#/components/ui/badge";
import { Button } from "#/components/ui/button";
import { useTrackPreference } from "#/hooks/useTrackPreference";
import { useTrackTags } from "#/hooks/useTrackTags";
import {
  decodeHtmlEntities,
  formatCount,
  formatDateTime,
  formatDuration,
  formatReleaseDate,
} from "#/lib/format";

export function TrackDetail() {
  const { id } = useParams<{ id: string }>();
  const trackId = id ?? "";

  const { data, error } = useGetTrackDetailApiV1TracksTrackIdGet(trackId, {
    query: { staleTime: 2 * 60_000 },
  });

  const track = data?.status === 200 ? data.data : undefined;
  const [playlistOpen, setPlaylistOpen] = useState(false);
  const setPreference = useTrackPreference();
  const { addTag, removeTag } = useTrackTags();
  const back = <BackLink to="/library">Library</BackLink>;

  if (!track || isNotFound(error)) {
    return (
      <DetailFallback
        noun="track"
        error={error}
        back={back}
        skeleton={<DetailSkeleton cards={4} hasActions />}
      />
    );
  }

  const likeEntries = Object.entries(track.like_status);
  const hasPlays = track.play_summary.total_plays > 0;

  return (
    <div>
      <title>{`${track.title} — Mixd`}</title>
      {back}

      <PageHeader
        title={track.title}
        description={<ArtistCredits artists={track.artists} />}
        action={
          <>
            <Button
              variant="outline"
              size="sm"
              onClick={() => setPlaylistOpen(true)}
            >
              <ListPlus className="mr-1.5 size-3.5" />
              Add to playlist
            </Button>
            <MergeTrackDialog winner={track} />
          </>
        }
      />
      <AddToPlaylistDialog
        open={playlistOpen}
        onOpenChange={setPlaylistOpen}
        tracks={[track]}
      />

      {track.outside_library && <OutsideLibraryNote />}

      {/* Core metadata */}
      <DetailFields>
        {track.album && (
          <DetailField label="Album">
            <AlbumLink track={track} />
          </DetailField>
        )}
        <DetailField label="Duration">
          {formatDuration(track.duration_ms)}
        </DetailField>
        {track.release_date && (
          <DetailField label="Release Date">
            {formatReleaseDate(track.release_date)}
          </DetailField>
        )}
        {track.isrc && (
          <DetailField label="ISRC">
            <code className="font-mono text-xs">{track.isrc}</code>
          </DetailField>
        )}
      </DetailFields>

      {/* Preference */}
      <div className="mb-6 flex items-center gap-3">
        <span className="text-xs font-medium uppercase tracking-wider text-text-faint">
          Preference
        </span>
        <PreferenceToggle
          value={track.preference ?? null}
          onChange={(state) => setPreference([track], state)}
        />
      </div>

      <div className="mb-6 flex items-start gap-3">
        <span className="pt-1.5 text-xs font-medium uppercase tracking-wider text-text-faint">
          Tags
        </span>
        <TagEditor
          value={track.tags ?? []}
          onAdd={(tag) => addTag(track, tag)}
          onRemove={(tag) => removeTag(track, tag)}
        />
      </div>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        {/* Connector Mappings with Provenance */}
        <DetailSection title="Connectors">
          {track.connector_mappings.length === 0 ? (
            <p className="text-sm text-text-muted">No connector mappings.</p>
          ) : (
            <MappingList
              trackId={track.id}
              mappings={track.connector_mappings}
              trackTitle={track.title}
            />
          )}
        </DetailSection>

        {/* Like Status */}
        <DetailSection title="Like Status">
          {likeEntries.length === 0 ? (
            <p className="text-sm text-text-muted">No like data.</p>
          ) : (
            <ul className="grid grid-cols-[auto_auto_1fr] items-center gap-x-3 gap-y-2 text-sm">
              {likeEntries.map(([service, status]) => (
                <li
                  key={service}
                  className="col-span-3 grid grid-cols-subgrid items-center"
                >
                  <span className="capitalize text-text">{service}</span>
                  {status.is_liked ? (
                    <Badge
                      variant="default"
                      className="bg-status-liked/15 text-status-liked border-status-liked/30"
                    >
                      Liked
                    </Badge>
                  ) : (
                    <Badge variant="outline" className="text-text-muted">
                      Not liked
                    </Badge>
                  )}
                  {status.liked_at ? (
                    <span className="text-xs text-text-muted">
                      {formatDateTime(status.liked_at)}
                    </span>
                  ) : (
                    <span />
                  )}
                </li>
              ))}
            </ul>
          )}
        </DetailSection>

        {/* Play Summary */}
        <DetailSection title="Play History">
          {!hasPlays ? (
            <p className="text-sm text-text-muted">No play history recorded.</p>
          ) : (
            <>
              <dl className="space-y-2">
                <DetailField label="Total Plays">
                  <span className="tabular-nums">
                    {formatCount(track.play_summary.total_plays)}
                  </span>
                </DetailField>
                <DetailField label="First Played">
                  {formatDateTime(track.play_summary.first_played)}
                </DetailField>
                <DetailField label="Last Played">
                  {formatDateTime(track.play_summary.last_played)}
                </DetailField>
              </dl>
              <TrackPlaysSection
                trackId={track.id}
                totalPlays={track.play_summary.total_plays}
              />
            </>
          )}
        </DetailSection>

        {/* Playlists */}
        <DetailSection title="Playlists">
          {track.playlists.length === 0 ? (
            <p className="text-sm text-text-muted">Not in any playlists.</p>
          ) : (
            <ul className="space-y-1">
              {track.playlists.map((p) => (
                <li key={p.id}>
                  <Link
                    to={`/playlists/${p.id}`}
                    className="text-sm text-text hover:text-primary transition-colors"
                  >
                    {p.name}
                  </Link>
                  {p.description && (
                    <p className="text-xs text-text-muted line-clamp-1">
                      {decodeHtmlEntities(p.description)}
                    </p>
                  )}
                </li>
              ))}
            </ul>
          )}
        </DetailSection>
      </div>
    </div>
  );
}
