"""Find the library's track for a song that plays, and tag or rate it.

A song joins the library with its first mark, not when it is shown.
"""

import asyncio
from collections.abc import Sequence
from contextlib import suppress
from datetime import UTC, datetime
from typing import Final

from attrs import define

from src.application.services.track_resolution import TrackResolutionService
from src.application.use_cases._shared.connector_resolver import (
    resolve_track_payload_connector,
)
from src.application.use_cases._shared.track_annotations import read_track_annotations
from src.application.use_cases.set_track_preferences import (
    PreferenceChange,
    SetTrackPreferencesCommand,
    SetTrackPreferencesUseCase,
)
from src.application.use_cases.tag_track import TagTrackCommand, TagTrackUseCase
from src.domain.entities import ConnectorTrack, Track
from src.domain.entities.preference import PreferenceState
from src.domain.exceptions import NotFoundError, ServiceUnavailableError
from src.domain.matching.batch_answers import BatchAnswers
from src.domain.repositories.uow import UnitOfWorkProtocol

# A connector asks again for a minute or more, which is right for an import. Here
# somebody waits.
SONG_TIMEOUT_SECONDS: Final = 10.0


@define(frozen=True, slots=True)
class PlayingTrack:
    """The library's track for a song, with the user's marks on it."""

    track: Track
    preference: PreferenceState | None
    tags: Sequence[str]


async def _mapped_track(
    service: str, song_id: str, uow: UnitOfWorkProtocol, *, user_id: str
) -> Track | None:
    """The track that is known by this id, without asking the service."""
    mapped = await uow.get_connector_repository().find_tracks_by_connectors(
        [(service, song_id)], user_id=user_id
    )
    return mapped.get((service, song_id))


async def _read_song(
    service: str, song_id: str, uow: UnitOfWorkProtocol
) -> ConnectorTrack | None:
    """What the service says about a song. None: it doesn't know the id.

    It ends the transaction first, so that none stays open while the service is
    asked.

    Raises:
        ServiceUnavailableError: The service gave no answer.
    """
    await uow.commit()
    connector = resolve_track_payload_connector(service, uow)
    answers = BatchAnswers[str, ConnectorTrack](unanswered=frozenset({song_id}))
    with suppress(TimeoutError):
        async with asyncio.timeout(SONG_TIMEOUT_SECONDS):
            answers = await connector.get_track_payloads([song_id])
    if song_id in answers.unanswered:
        label = uow.get_service_connector_provider().describe(service).display_name
        raise ServiceUnavailableError(
            f"{label} gave no answer about this song. Try again."
        )
    return answers.found.get(song_id)


async def _with_marks(
    track: Track, uow: UnitOfWorkProtocol, *, user_id: str
) -> PlayingTrack:
    marks = await read_track_annotations([track.id], uow, user_id=user_id)
    return PlayingTrack(
        track=track,
        preference=marks.preferences.get(track.id),
        tags=marks.tags.get(track.id, []),
    )


@define(frozen=True, slots=True)
class FindPlayingTrackCommand:
    user_id: str
    service: str
    song_id: str


@define(frozen=True, slots=True)
class FindPlayingTrackResult:
    """``playing`` is None when the library doesn't have the song."""

    playing: PlayingTrack | None


@define(slots=True)
class FindPlayingTrackUseCase:
    """Says which track a mark on the song would go to. Stores nothing."""

    async def execute(
        self, command: FindPlayingTrackCommand, uow: UnitOfWorkProtocol
    ) -> FindPlayingTrackResult:
        service, song_id, user_id = command.service, command.song_id, command.user_id
        async with uow:
            track = await _mapped_track(service, song_id, uow, user_id=user_id)
            if track is None and (song := await _read_song(service, song_id, uow)):
                found = await TrackResolutionService().find(
                    service, [song], uow, user_id=user_id
                )
                track = found.get(song_id)
            if track is None:
                return FindPlayingTrackResult(None)
            return FindPlayingTrackResult(
                await _with_marks(track, uow, user_id=user_id)
            )


@define(frozen=True, slots=True)
class MarkPlayingSongCommand:
    """One mark: a tag, or a rating."""

    user_id: str
    service: str
    song_id: str
    marked_at: datetime
    raw_tag: str | None = None
    preference: PreferenceState | None = None

    def __attrs_post_init__(self) -> None:
        if (self.raw_tag is None) == (self.preference is None):
            raise ValueError("Give either a tag or a preference")


@define(frozen=True, slots=True)
class MarkPlayingSongResult:
    """The track with the marks on it now, and ``before`` this one."""

    playing: PlayingTrack
    before: PlayingTrack


@define(slots=True)
class MarkPlayingSongUseCase:
    async def execute(
        self, command: MarkPlayingSongCommand, uow: UnitOfWorkProtocol
    ) -> MarkPlayingSongResult:
        """Tag or rate a song, and bring it into the library if it is new.

        The song and its mark are stored in one transaction: the one of the tag or
        rating use case, which commits both or neither.

        Raises:
            NotFoundError: The service doesn't know the song.
            ServiceUnavailableError: The service gave no answer about a new song.
        """
        service, song_id, user_id = command.service, command.song_id, command.user_id
        async with uow:
            track = await _mapped_track(service, song_id, uow, user_id=user_id)
            if track is None:
                song = await _read_song(service, song_id, uow)
                if song is None:
                    raise NotFoundError("The service doesn't know this song any more.")
                [track] = await TrackResolutionService().ingest(
                    service, [song], uow, user_id=user_id
                )
            before = await _with_marks(track, uow, user_id=user_id)
            await _mark(track, command, uow)
            # A mark that was there already commits nothing by itself.
            await uow.commit()
            return MarkPlayingSongResult(
                playing=await _with_marks(track, uow, user_id=user_id), before=before
            )


async def _mark(
    track: Track, command: MarkPlayingSongCommand, uow: UnitOfWorkProtocol
) -> None:
    if command.raw_tag is not None:
        _ = await TagTrackUseCase().execute(
            TagTrackCommand(
                user_id=command.user_id,
                track_id=track.id,
                raw_tag=command.raw_tag,
                source="manual",
                tagged_at=command.marked_at,
            ),
            uow,
        )
        return
    _ = await SetTrackPreferencesUseCase().execute(
        SetTrackPreferencesCommand(
            user_id=command.user_id,
            changes=[PreferenceChange(track.id, command.preference)],
            source="manual",
            preferred_at=command.marked_at,
        ),
        uow,
    )


async def run_find_playing_track(
    user_id: str, service: str, song_id: str
) -> PlayingTrack | None:
    """Look the song up in the library via execute_use_case."""
    from src.application.runner import execute_use_case

    command = FindPlayingTrackCommand(user_id, service, song_id)
    result = await execute_use_case(
        lambda uow: FindPlayingTrackUseCase().execute(command, uow), user_id=user_id
    )
    return result.playing


async def run_mark_playing_song(
    user_id: str,
    service: str,
    song_id: str,
    *,
    raw_tag: str | None = None,
    preference: PreferenceState | None = None,
) -> MarkPlayingSongResult:
    """Record the user's own mark, dated now, via execute_use_case."""
    from src.application.runner import execute_use_case

    command = MarkPlayingSongCommand(
        user_id=user_id,
        service=service,
        song_id=song_id,
        marked_at=datetime.now(UTC),
        raw_tag=raw_tag,
        preference=preference,
    )
    return await execute_use_case(
        lambda uow: MarkPlayingSongUseCase().execute(command, uow), user_id=user_id
    )
