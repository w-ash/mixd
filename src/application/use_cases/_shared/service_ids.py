"""A song's id on another service, looked up where mixd doesn't know it yet."""

from collections.abc import Mapping, Sequence
from uuid import UUID

from attrs import define

from src.application.use_cases.match_and_identify_tracks import (
    MatchAndIdentifyTracksCommand,
    MatchAndIdentifyTracksUseCase,
)
from src.domain.entities import Track, TrackList
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class SongsOnService:
    """Songs with the id that a service has for them.

    A song without an id there is not on the service, as far as mixd knows, unless
    it is ``unanswered``: then the lookup failed, for the reason given.
    """

    songs: Sequence[Track]
    unanswered: Mapping[UUID, str]


async def with_service_ids(
    songs: Sequence[Track],
    service: str,
    connector: object,
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
) -> SongsOnService:
    """Give each song its id on a service, in the order given. The caller commits.

    A song that the service didn't have is asked for again only when its clock is due.

    Raises:
        ConnectorActionRequiredError: If the user has to act first, for example to
            sign in to the service again. The ids that were found before are stored,
            so the caller commits then too.
    """
    unknown = [s for s in songs if service not in s.connector_track_identifiers]
    if not unknown:
        return SongsOnService(songs, {})
    answers = await MatchAndIdentifyTracksUseCase().execute(
        MatchAndIdentifyTracksCommand(
            user_id=user_id,
            tracklist=TrackList(tracks=unknown),
            connector=service,
            connector_instance=connector,
        ),
        uow,
    )
    found = answers.identity_mappings
    return SongsOnService(
        [found[song.id].track if song.id in found else song for song in songs],
        answers.unanswered,
    )
