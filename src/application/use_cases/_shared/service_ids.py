"""A song's id on another service, looked up where mixd doesn't know it yet."""

from collections.abc import Mapping, Sequence
from uuid import UUID

from attrs import define

from src.application.use_cases._shared.batch_commit import commit_batch
from src.application.use_cases.match_and_identify_tracks import (
    MatchAndIdentifyTracksCommand,
    MatchAndIdentifyTracksUseCase,
)
from src.domain.entities import Track, TrackList
from src.domain.exceptions import ConnectorActionRequiredError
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
    """Give each song its id on a service, in the order given, and commit what it found.

    A song that the service didn't have is asked for again only when its clock is due.

    Raises:
        ConnectorActionRequiredError: If the user has to act first, for example to
            sign in to the service again. The ids that were found before stay.
    """
    unknown = list(
        {
            s.id: s for s in songs if service not in s.connector_track_identifiers
        }.values()
    )
    if not unknown:
        return SongsOnService(songs, {})
    try:
        answers = await MatchAndIdentifyTracksUseCase().execute(
            MatchAndIdentifyTracksCommand(
                user_id=user_id,
                tracklist=TrackList(tracks=unknown),
                connector=service,
                connector_instance=connector,
            ),
            uow,
        )
    except ConnectorActionRequiredError:
        await commit_batch(uow)
        raise
    await commit_batch(uow)
    found = answers.identity_mappings
    return SongsOnService(
        [found[song.id].track if song.id in found else song for song in songs],
        answers.unanswered,
    )


async def settle_unanswered(
    found: SongsOnService,
    service: str,
    connector: object,
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
) -> SongsOnService:
    """Tell a song that never gets an answer from a service that is down.

    If the service answers for a song that it has, it is asked for each unanswered
    song once more, one by one. A song without an answer then counts as not there.
    """
    if not found.unanswered or not await _answers_searches(
        found.songs, service, connector, uow
    ):
        return found
    by_id = {song.id: song for song in found.songs}
    for song_id in found.unanswered:
        again = await with_service_ids(
            [by_id[song_id]], service, connector, uow, user_id=user_id
        )
        by_id[song_id] = again.songs[0]
    return SongsOnService([by_id[song.id] for song in found.songs], {})


async def _answers_searches(
    songs: Sequence[Track], service: str, connector: object, uow: UnitOfWorkProtocol
) -> bool:
    """Ask a service for a song that it is known to have. False without such a song."""
    known = [song for song in songs if service in song.connector_track_identifiers]
    # Some services are asked by ISRC only.
    asked = next((song for song in known if song.isrc), known[0] if known else None)
    if asked is None:
        return False
    answer = await uow.get_track_identity_service().get_raw_external_matches(
        [asked], service, connector
    )
    return asked.id not in answer.unanswered.keys() | answer.not_asked
