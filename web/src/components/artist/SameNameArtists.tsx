import { type ReactNode, useId } from "react";
import { Link } from "react-router";

import type { ArtistDetailSchema } from "#/api/generated/model/artistDetailSchema";
import type { ComparedArtistSchema } from "#/api/generated/model/comparedArtistSchema";
import { DetailSection } from "#/components/shared/detail";
import { Button } from "#/components/ui/button";
import { useArtistAnswer } from "#/hooks/useArtistAnswer";
import { formatCount } from "#/lib/format";
import { pluralize, pluralSuffix } from "#/lib/pluralize";

/** Who says that an artist is the same as the one of the page. */
const JOINED_BY = {
  musicbrainz: "MusicBrainz lists both Spotify pages under one artist.",
  user: "You said this is the same artist.",
};

/** Who says that it is a different one. */
const SET_APART_BY = {
  musicbrainz: "MusicBrainz lists them as different artists.",
  user: "You said this is a different artist.",
};

interface RowProps {
  artist: ComparedArtistSchema;
  /** The artist that the page shows. */
  pageArtistId: string;
}

/** What the library has of an artist: "3 tracks, including *Kelp*". */
function LibraryTracks({
  artist: { track_count: count, example_title: title },
}: Pick<RowProps, "artist">) {
  if (count === 0) return "No tracks in your library";
  return (
    <>
      {formatCount(count)} track{pluralSuffix(count)}
      {title && (
        <>
          {count > 1 ? ", including " : ", "}
          <cite>{title}</cite>
        </>
      )}
    </>
  );
}

/** One artist: its name, what tells it apart, who decided, and the answers. */
function ArtistRow({
  artist,
  name,
  reason,
  factsId,
  children,
}: {
  artist: ComparedArtistSchema;
  name: ReactNode;
  /** Null while nobody decided. */
  reason: string | null;
  factsId: string;
  children: ReactNode;
}) {
  return (
    // Two buttons take a line of their own where the text would get too narrow.
    <li className="flex flex-wrap items-center gap-3 py-3 first:pt-0 last:pb-0">
      <div className="min-w-44 flex-1 wrap-anywhere">
        <p className="text-sm font-medium text-text">{name}</p>
        <div id={factsId} className="text-xs text-text-muted">
          <p>
            {artist.disambiguation && `${artist.disambiguation} · `}
            <LibraryTracks artist={artist} />
          </p>
          {reason && <p>{reason}</p>}
        </div>
      </div>
      <div className="action-row">{children}</div>
    </li>
  );
}

/** The answers of one row, and what its buttons share. */
function useRowAnswer(pageArtistId: string) {
  const { isPending, ...answers } = useArtistAnswer(pageArtistId);
  const factsId = useId();
  const button = {
    size: "sm",
    variant: "outline",
    disabled: isPending,
    // The rows can all have one name, so a button alone does not say which.
    "aria-describedby": factsId,
  } as const;
  return { ...answers, factsId, button };
}

function IncludedArtist({ artist, pageArtistId }: RowProps) {
  const { separate, factsId, button } = useRowAnswer(pageArtistId);
  return (
    <ArtistRow
      artist={artist}
      name={artist.name}
      reason={artist.decided_by && JOINED_BY[artist.decided_by]}
      factsId={factsId}
    >
      <Button {...button} onClick={() => separate(artist)}>
        Separate
      </Button>
    </ArtistRow>
  );
}

function OtherArtist({ artist, pageArtistId }: RowProps) {
  const { join, keepApart, factsId, button } = useRowAnswer(pageArtistId);
  return (
    <ArtistRow
      artist={artist}
      name={
        <Link
          to={`/artists/${artist.id}`}
          viewTransition
          className="transition-colors hover:text-primary"
        >
          {artist.name}
        </Link>
      }
      reason={artist.decided_by && SET_APART_BY[artist.decided_by]}
      factsId={factsId}
    >
      {!artist.decided_by && (
        <Button {...button} onClick={() => keepApart(artist)}>
          Different artists
        </Button>
      )}
      <Button {...button} onClick={() => join(artist)}>
        Same artist
      </Button>
    </ArtistRow>
  );
}

/** Artists under a title, with a line that says what the buttons do. */
function ArtistsSection({
  title,
  hint,
  children,
}: {
  title: string;
  hint: string;
  children: ReactNode;
}) {
  return (
    <DetailSection title={title} className="md:col-span-2">
      <p className="mb-4 text-sm text-text-muted">{hint}</p>
      <ul className="divide-y divide-border-muted">{children}</ul>
    </DetailSection>
  );
}

const isSpelledAs = (name: string, other: string) =>
  name.localeCompare(other, undefined, { sensitivity: "base" }) === 0;

/**
 * The artists that the one of the page includes, and the others that can be the
 * same: those with its name, and those that the user called different. The user
 * says here which of them are the same artist.
 */
export function SameNameArtists({
  artist: { id, name, includes = [], others = [] },
}: {
  artist: ArtistDetailSchema;
}) {
  const isOpen = others.some(({ decided_by }) => !decided_by);
  // Only an artist that the user called different can have another name.
  const shareName = others.every(
    (other) => other.decided_by !== "user" || isSpelledAs(other.name, name),
  );
  return (
    <>
      {includes.length > 0 && (
        <ArtistsSection
          title={`Includes ${pluralize(includes.length, "other artist")}`}
          hint={
            includes.length === 1
              ? "Its tracks and plays are counted here. “Separate” shows it on its own again. You can undo it."
              : "Their tracks and plays are counted here. “Separate” shows one on its own again. You can undo it."
          }
        >
          {includes.map((artist) => (
            <IncludedArtist key={artist.id} artist={artist} pageArtistId={id} />
          ))}
        </ArtistsSection>
      )}
      {others.length > 0 && (
        <ArtistsSection
          title={shareName ? `Other artists named ${name}` : "Other artists"}
          hint={
            isOpen
              ? "“Same artist” shows both as one, with all their tracks and plays. “Different artists” keeps them apart. You can undo either."
              : "“Same artist” shows both as one, with all their tracks and plays. You can undo it."
          }
        >
          {others.map((artist) => (
            <OtherArtist key={artist.id} artist={artist} pageArtistId={id} />
          ))}
        </ArtistsSection>
      )}
    </>
  );
}
