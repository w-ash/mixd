import { ListPlus } from "lucide-react";
import { useRef, useState } from "react";
import { useParams } from "react-router";

import { isNotFound } from "#/api/client";
import type { TrackDetailSchema } from "#/api/generated/model";
import { useGetTrackDetailApiV1TracksTrackIdGet } from "#/api/generated/tracks/tracks";
import { AlbumCover } from "#/components/album/AlbumCover";
import { AlbumCoverLink } from "#/components/album/AlbumCoverLink";
import { PageHeader } from "#/components/layout/PageHeader";
import { TrackPlaysSection } from "#/components/plays/TrackPlaysSection";
import { AddToPlaylistDialog } from "#/components/shared/AddToPlaylistDialog";
import { AlbumLink } from "#/components/shared/AlbumLink";
import { ArtistCredits } from "#/components/shared/ArtistCredits";
import { BackLink } from "#/components/shared/BackLink";
import { DetailFallback } from "#/components/shared/DetailFallback";
import { OutsideLibraryNote } from "#/components/shared/OutsideLibraryNote";
import { PreferenceToggle } from "#/components/shared/PreferenceToggle";
import { DetailSkeleton } from "#/components/shared/skeletons";
import { ListenOn } from "#/components/track/ListenOn";
import { MatchingDetails } from "#/components/track/MatchingDetails";
import { MatchNote } from "#/components/track/MatchNote";
import { TrackPlaylists } from "#/components/track/TrackPlaylists";
import { TrackTags } from "#/components/track/TrackTags";
import { Button } from "#/components/ui/button";
import { useConfirmMatch } from "#/hooks/useConfirmMatch";
import { useTrackPreference } from "#/hooks/useTrackPreference";
import { HERO_COVER_SIZE } from "#/lib/album";
import { formatDuration, formatReleaseYear } from "#/lib/format";
import { doubtfulMatches } from "#/lib/match-check";

/** The pages that link to a song, besides the Library. */
const ORIGINS = {
  "/library/plays": "Plays",
  "/playlists/": "Playlist",
  "/albums/": "Album",
  "/artists/": "Artist",
};

function TrackCover({ track }: { track: TrackDetailSchema }) {
  const cover = {
    title: track.album ?? track.title,
    cover_url: track.cover_url ?? null,
  };
  const props = { className: HERO_COVER_SIZE, hero: true };
  if (!track.album_id) return <AlbumCover album={cover} {...props} />;
  return <AlbumCoverLink album={{ ...cover, id: track.album_id }} {...props} />;
}

/** The album, its year and the length. What is not known is left out. */
function TrackFacts({ track }: { track: TrackDetailSchema }) {
  const facts = [
    track.release_date && formatReleaseYear(track.release_date),
    track.duration_ms !== null &&
      track.duration_ms !== undefined &&
      formatDuration(track.duration_ms),
  ].filter(Boolean);
  if (!track.album && facts.length === 0) return null;
  return (
    <span className="block text-sm tabular-nums">
      <AlbumLink track={track} />
      {track.album && facts.length > 0 && " · "}
      {facts.join(" · ")}
    </span>
  );
}

function LoadedTrack({ track }: { track: TrackDetailSchema }) {
  const [playlistOpen, setPlaylistOpen] = useState(false);
  const [matchingOpen, setMatchingOpen] = useState(
    () => doubtfulMatches(track).length > 0,
  );
  const matching = useRef<HTMLDetailsElement>(null);
  const setPreference = useTrackPreference();

  const focusMatching = () =>
    matching.current?.querySelector("summary")?.focus({ preventScroll: true });
  const showMatching = () => {
    const section = matching.current;
    if (!section) return;
    section.open = true;
    section.scrollIntoView();
    focusMatching();
  };
  const confirmation = useConfirmMatch(track.id, focusMatching);

  return (
    <>
      <PageHeader
        art={<TrackCover track={track} />}
        title={track.title}
        description={
          <>
            <ArtistCredits artists={track.artists} />
            <TrackFacts track={track} />
          </>
        }
        action={
          <Button
            variant="outline"
            size="sm"
            onClick={() => setPlaylistOpen(true)}
          >
            <ListPlus className="mr-1.5 size-3.5" />
            Add to playlist
          </Button>
        }
      >
        <PreferenceToggle
          value={track.preference ?? null}
          onChange={(state) => setPreference([track], state)}
          showMeaning
        />
        <TrackTags track={track} />
        <ListenOn mappings={track.connector_mappings} />
      </PageHeader>
      <AddToPlaylistDialog
        open={playlistOpen}
        onOpenChange={setPlaylistOpen}
        tracks={[track]}
      />

      {track.outside_library && <OutsideLibraryNote />}
      <MatchNote
        track={track}
        onCheck={showMatching}
        confirmation={confirmation}
      />

      <div className="grid grid-cols-1 items-start gap-4 md:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <TrackPlaysSection trackId={track.id} summary={track.play_summary} />
        <TrackPlaylists playlists={track.playlists} />
        <div className="md:col-span-2">
          <MatchingDetails
            ref={matching}
            track={track}
            confirmation={confirmation}
            isOpen={matchingOpen}
            onOpenChange={setMatchingOpen}
          />
        </div>
      </div>
    </>
  );
}

export function TrackDetail() {
  const { id } = useParams<{ id: string }>();
  const { data, error } = useGetTrackDetailApiV1TracksTrackIdGet(id ?? "", {
    query: { staleTime: 2 * 60_000 },
  });

  const track = data?.status === 200 ? data.data : undefined;
  const back = (
    <BackLink to="/library" origins={ORIGINS}>
      Library
    </BackLink>
  );

  if (!track || isNotFound(error)) {
    return (
      <DetailFallback
        noun="track"
        error={error}
        back={back}
        skeleton={
          <DetailSkeleton cards={2} hasActions hasRows art={HERO_COVER_SIZE} />
        }
      />
    );
  }

  return (
    <div>
      <title>{`${track.title} — Mixd`}</title>
      {back}
      {/* Keyed, so what the user opened does not follow them to another song. */}
      <LoadedTrack key={track.id} track={track} />
    </div>
  );
}
