"""Which album a track or a service's edition belongs on, over stored rows.

An import knows this from the payload in its hand. This port answers it for
what is stored: the tracks that are on no album yet, the albums that share a
name or a release group, and the join of two of them.
"""

from collections.abc import Awaitable, Mapping, Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from attrs import define

from src.domain.entities.track import ConnectorTrack, Track
from src.domain.matching.album_resolution import NamedTracks, ShelvedAlbum


@define(frozen=True, slots=True)
class UnplacedTrack:
    """A track on no album, and the service record that puts it on one.

    Both ids are of stored rows: a connector track and its connector album.
    """

    connector_track_id: UUID
    connector_album_id: UUID


class AlbumPlacementRepositoryProtocol(Protocol):
    """Reads and writes that decide membership of an album.

    Where ``track_ids`` is None, a method covers all of the user's tracks.
    """

    def link_stored_albums(
        self, *, user_id: str, track_ids: Sequence[UUID] | None = None
    ) -> Awaitable[int]:
        """Link the stored payloads of unplaced tracks to the album they name.

        For payloads that were stored without the link. Creates the service's
        album record where there is none. Returns the number of links made.
        """
        ...

    def fill_stored_facts(self, connector_album_ids: Sequence[UUID]) -> Awaitable[int]:
        """Give the service albums the format, date and covers of their stored payloads.

        For those that an earlier release stored without them. A fact that is there
        stays. Returns how many changed.
        """
        ...

    def list_unplaced_tracks(
        self, *, user_id: str, track_ids: Sequence[UUID] | None = None
    ) -> Awaitable[list[UnplacedTrack]]:
        """The tracks on no album that a service puts on one of its albums.

        One entry for each track, with those of one service album together. Of
        the track's live mappings that name an album, a primary one decides,
        then one whose album has the track's own album name, then the most
        confident, then the oldest. MusicBrainz does not count: a match stores
        one of the releases that a recording is on, which can be a compilation.
        """
        ...

    def load_payloads(
        self, connector_track_ids: Sequence[UUID], *, user_id: str
    ) -> Awaitable[list[tuple[Track, ConnectorTrack]]]:
        """The canonical and the stored payload of each connector track.

        The payload carries its album's title, credits and own payload, as one
        that a connector converts does.
        """
        ...

    def list_named_only_tracks(
        self, *, user_id: str, track_ids: Sequence[UUID] | None = None
    ) -> Awaitable[list[NamedTracks]]:
        """The tracks that name an album and are on none, by album and first credit.

        All of the user's, or those in ``track_ids``.
        """
        ...

    def place_by_name(
        self, named: Sequence[NamedTracks], *, user_id: str
    ) -> Awaitable[int]:
        """Put each track on the one album that has the name it gives.

        Returns how many were placed. A name that no album or several have
        places nothing.
        """
        ...

    def release_track(
        self,
        track_id: UUID,
        *,
        left_by: UUID,
        mapped_at: datetime | None,
        user_id: str,
    ) -> Awaitable[None]:
        """Take a track off the album that a service record took away with it.

        ``left_by`` is the connector track that the track was mapped to, since
        ``mapped_at``. The track stays where another of its services puts it.
        Its album name goes when it is that record's, and no other of its
        records gives it too: otherwise the name would lead back to the same
        album. A Last.fm play states no album, so its row copies the track's.
        One first stored after ``mapped_at`` copied the name that is leaving,
        and does not count.
        """
        ...

    def find_by_titles(
        self, titles: Sequence[str], *, user_id: str
    ) -> Awaitable[list[ShelvedAlbum]]:
        """The user's albums with one of these titles, whatever the case."""
        ...

    def find_by_release_groups(
        self, mbids: Sequence[str], *, user_id: str
    ) -> Awaitable[list[ShelvedAlbum]]:
        """The user's albums that are on one of these release groups."""
        ...

    def find_by_barcodes(
        self, barcodes: Sequence[str], *, user_id: str
    ) -> Awaitable[list[ShelvedAlbum]]:
        """The user's albums that are mapped to an edition with one of these barcodes."""
        ...

    def merge(self, joined: Mapping[UUID, UUID], *, user_id: str) -> Awaitable[None]:
        """Make each album (key) part of another (value), and delete it.

        Its tracks and mappings move. The album that stays keeps its title, its
        credits, and its primary editions.
        """
        ...
