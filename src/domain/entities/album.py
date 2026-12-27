"""Album aggregate and its connector-side records.

The canonical :class:`Album` is the abstract work (a MusicBrainz release
group), per-user like the canonical artist. :class:`ConnectorAlbum` is one
service's own edition and is global, and :class:`AlbumMapping` is the per-user
statement that one edition *is* an edition of one canonical album.

Track order is an edition fact, never an album one: the same album has 12
tracks on one service and 16 on another. It travels on
:class:`ConnectorAlbumPlacement` and on the connector track.
"""

from datetime import datetime
import re
from typing import Final, Literal, TypeIs, cast, get_args
from uuid import UUID, uuid7

import attrs
from attrs import define, field, validators

from .album_facts import AlbumCover, AlbumFacts
from .shared import JsonDict
from .track import (
    ArtistCredit,
    ConnectorArtistCredit,
    ConnectorTrack,
    credits_display,
    validate_artist_credits,
    validate_connector_credits,
)
from .track_mapping import LiveMapping

# The MusicBrainz release-group primary type. Broadcast and unknown types read
# as "other"; compilation, live, and remix are secondary types.
type AlbumType = Literal["album", "single", "ep", "other"]

# ``cast("object", ...)`` keeps the PEP 695 ``__value__`` (typed Any) out of
# strict type checking — the idiom ``track_mapping.py`` uses.
ALBUM_TYPES: Final[frozenset[AlbumType]] = frozenset(
    get_args(cast("object", AlbumType.__value__))
)
"""Runtime membership test for :data:`AlbumType`, derived from the alias."""


_YEAR: Final = re.compile(r"[1-9][0-9]{3}")


def is_album_type(value: str) -> TypeIs[AlbumType]:
    """Narrow a persisted string to the domain vocabulary."""
    return value in ALBUM_TYPES


def _validate_album_artists(
    instance: Album,
    _attribute: attrs.Attribute[tuple[ArtistCredit, ...]],
    value: tuple[ArtistCredit, ...],
) -> None:
    """Validate credits: only a various-artists album may have none."""
    if not value and not instance.is_various:
        raise ValueError("Album must have at least one artist unless it is various")
    validate_artist_credits(value)


@define(frozen=True, slots=True)
class Album:
    """A canonical album in one user's library.

    ``release_group_mbid`` is the identity anchor when present but a
    *reference, not a key*: two canonical albums can sit on one release group.
    ``title`` is non-unique too. Identity uniqueness lives in the mappings.

    ``is_various`` marks an album with no single artist; there is no "Various
    Artists" artist to credit. ``secondary_types`` holds the MusicBrainz
    secondary types in lower case (compilation, live, remix, dj-mix, ...).
    """

    title: str = field(validator=validators.instance_of(str))
    # Tenant is always explicit: no default at any layer (v0.12.0.2).
    user_id: str = field(kw_only=True)
    artists: tuple[ArtistCredit, ...] = field(
        kw_only=True, converter=tuple, validator=_validate_album_artists
    )
    is_various: bool = field(default=False, kw_only=True)
    release_date: datetime | None = field(default=None, kw_only=True)
    album_type: AlbumType | None = field(default=None, kw_only=True)
    secondary_types: frozenset[str] = field(
        factory=frozenset[str], converter=frozenset, kw_only=True
    )
    release_group_mbid: str | None = field(default=None, kw_only=True)
    # When the services were last asked about the album. Only a read sets it.
    enriched_at: datetime | None = field(default=None, kw_only=True)
    id: UUID = field(factory=uuid7, kw_only=True)

    @property
    def artists_display(self) -> str:
        """Credited names joined for display. Only a various-artists album has none."""
        return credits_display(self.artists) or "Various Artists"


def described_by_editions(
    album: Album, *, format: str | None, released: datetime | None
) -> Album:
    """The album with the type and the date of its editions, where it has none.

    A service's "compilation" is an album with a secondary type at MusicBrainz.
    """
    if album.album_type is None and format is not None:
        if format == "compilation":
            album = attrs.evolve(
                album,
                album_type="album",
                secondary_types=album.secondary_types | {"compilation"},
            )
        elif is_album_type(format):
            album = attrs.evolve(album, album_type=format)
    return attrs.evolve(album, release_date=album.release_date or released)


@define(frozen=True, slots=True)
class ConnectorAlbum:
    """An album edition as one service states it.

    Global, like :class:`~src.domain.entities.track.ConnectorTrack`: no
    ``user_id``. ``title`` is the service's edition title, unstripped.
    ``family_identifier`` names the work the service files the edition under
    (a MusicBrainz release group, a Discogs master). The record of the work
    itself names its own identifier. ``format``, ``release_date`` and ``covers``
    are those of :class:`AlbumFacts`. ``raw_metadata`` is the service's answer, for
    the record: nothing reads it.
    """

    connector_name: str
    connector_album_identifier: str
    title: str
    # The service's own album credits; empty when it states none.
    artists: tuple[ConnectorArtistCredit, ...] = field(
        converter=tuple, validator=validate_connector_credits
    )
    family_identifier: str | None = None
    barcode: str | None = None
    format: str | None = None
    release_date: str | None = None
    covers: tuple[AlbumCover, ...] = field(default=(), converter=tuple)
    raw_metadata: JsonDict = field(factory=dict)
    last_updated: datetime | None = None
    id: UUID = field(factory=uuid7)

    @property
    def facts(self) -> AlbumFacts:
        """What a song's payload can state about it too."""
        return AlbumFacts(
            format=self.format, release_date=self.release_date, covers=self.covers
        )

    @property
    def release_year(self) -> int | None:
        """The year of the date that the service states ("1997", "1997-05-21")."""
        stated = _YEAR.match(self.release_date or "")
        return int(stated[0]) if stated else None

    @property
    def release_group_mbid(self) -> str | None:
        """The release group it is filed under. Only a MusicBrainz record has one."""
        return self.family_identifier if self.connector_name == "musicbrainz" else None


@define(frozen=True, slots=True, kw_only=True)
class AlbumMapping(LiveMapping):
    """Maps a canonical album to a connector album with confidence scoring.

    Several rows per service per one album are normal: each edition has its
    own id. ``is_primary`` picks the edition that orders the track listing.
    """

    album_id: UUID
    connector_album_id: UUID


@define(frozen=True, slots=True, kw_only=True)
class ConnectorAlbumPlacement:
    """Where one service's track record sits: the album edition and the position.

    ``album_identifier`` is the service's own album id, never a canonical
    ``albums.id``. ``artists`` are the album's own credits, not the track's;
    empty when the payload states none. ``facts`` is what else the payload states
    about the album. No field has a default, so each connector states what its
    payload does not carry.
    """

    album_identifier: str | None
    title: str | None
    artists: tuple[ConnectorArtistCredit, ...]
    facts: AlbumFacts
    disc_number: int | None
    track_number: int | None


def album_placement(track: ConnectorTrack) -> ConnectorAlbumPlacement:
    """Where a connector track sits on its service's album."""
    return ConnectorAlbumPlacement(
        album_identifier=track.album_identifier,
        title=track.album,
        artists=track.album_artists,
        facts=track.album_facts,
        disc_number=track.disc_number,
        track_number=track.track_number,
    )
