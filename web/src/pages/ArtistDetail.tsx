import { useParams } from "react-router";

import { isNotFound } from "#/api/client";
import { useGetArtistDetailApiV1ArtistsArtistIdGet } from "#/api/generated/artists/artists";
import { STALE, whileDetailsPending } from "#/api/query-client";
import { ArtistAlbumsSection } from "#/components/artist/ArtistAlbumsSection";
import { ArtistTracksSection } from "#/components/artist/ArtistTracksSection";
import { PageHeader } from "#/components/layout/PageHeader";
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
import { FavoriteToggle } from "#/components/shared/FavoriteToggle";
import { SMALL_BADGE } from "#/components/shared/MappingBadges";
import { DetailSkeleton } from "#/components/shared/skeletons";
import { Badge } from "#/components/ui/badge";
import { useArtistFavorite } from "#/hooks/useArtistFavorite";
import { formatCount } from "#/lib/format";
import { pluralSuffix } from "#/lib/pluralize";

// Not keyed on the generated `ArtistKind` union: a kind written by a newer
// backend renders its own name rather than failing to build.
const KIND_LABELS: Record<string, string> = {
  person: "Person",
  group: "Group",
  other: "Other",
};

/** Relations read off connector payloads — `same_as` reads as "same as". */
function relationLabel(relation: string): string {
  return relation.replace(/_/g, " ");
}

/** The artist's albums and tracks — their own queries, so they load independently. */
function MusicSections({
  artistId,
  outsideLibrary,
}: {
  artistId: string;
  outsideLibrary?: boolean;
}) {
  return (
    <>
      <DetailSection title="Albums" className="md:col-span-2">
        <ArtistAlbumsSection artistId={artistId} />
      </DetailSection>
      <DetailSection title="Tracks" className="md:col-span-2">
        <ArtistTracksSection
          artistId={artistId}
          outsideLibrary={outsideLibrary}
        />
      </DetailSection>
    </>
  );
}

export function ArtistDetail() {
  const { id } = useParams<{ id: string }>();
  const artistId = id ?? "";

  const { data, error } = useGetArtistDetailApiV1ArtistsArtistIdGet(artistId, {
    query: { staleTime: STALE.SLOW, refetchInterval: whileDetailsPending },
  });

  const { toggle } = useArtistFavorite();

  const artist = data?.status === 200 ? data.data : undefined;
  const back = <BackLink to="/artists">Artists</BackLink>;

  if (!artist || isNotFound(error)) {
    return (
      <DetailFallback
        noun="artist"
        error={error}
        back={back}
        // The music mounts under the skeleton rather than after it: its queries
        // are independent of this one, so making them wait would serialize
        // requests that can run together.
        skeleton={
          <div className="space-y-4">
            <DetailSkeleton cards={2} />
            <MusicSections artistId={artistId} />
          </div>
        }
      />
    );
  }

  const isFavorited = artist.is_favorited ?? false;
  const mappings = artist.connector_mappings ?? [];
  const related = artist.related ?? [];
  const trackCount = artist.track_count ?? 0;
  const playCount = artist.play_count ?? 0;

  return (
    <div>
      <title>{`${artist.name} — Mixd`}</title>
      {back}

      <PageHeader
        title={artist.name}
        action={
          <FavoriteToggle
            isFavorited={isFavorited}
            label={artist.name}
            onToggle={() => toggle(artistId, isFavorited)}
          />
        }
      />

      {/* Core metadata */}
      <DetailFields>
        {artist.kind && (
          <DetailField label="Kind">
            {KIND_LABELS[artist.kind] ?? artist.kind}
          </DetailField>
        )}
        {artist.mbid && <MusicBrainzField entity="artist" mbid={artist.mbid} />}
        <DetailField label="Tracks">
          <span className="tabular-nums">
            {formatCount(trackCount)} track{pluralSuffix(trackCount)}
          </span>
        </DetailField>
        <DetailField label="Plays">
          <span className="tabular-nums">
            {formatCount(playCount)} play{pluralSuffix(playCount)}
          </span>
        </DetailField>
      </DetailFields>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        <ConnectorMappingsSection
          records={mappings.map((m) => ({
            ...m,
            identifier: m.connector_artist_identifier,
          }))}
        />

        {/* Related projects — aliases, other spellings, band membership.
            Absent rather than empty: a connector that said nothing about an
            artist's relations is not the same as an artist who has none. */}
        {related.length > 0 && (
          <DetailSection title="Related Projects">
            <ul className="space-y-2">
              {related.map((r) => (
                <li
                  key={`${r.connector_name}-${r.relation}-${r.name}`}
                  className="flex flex-wrap items-center gap-2"
                >
                  <span className="text-sm text-text">{r.name}</span>
                  <Badge variant="outline" className={SMALL_BADGE}>
                    {relationLabel(r.relation)}
                  </Badge>
                  <span className="text-xs text-text-faint">
                    {r.connector_name}
                  </span>
                </li>
              ))}
            </ul>
          </DetailSection>
        )}

        <MusicSections artistId={artistId} outsideLibrary={trackCount === 0} />
      </div>
    </div>
  );
}
