"""Names for the things a proposal acts on.

A confirmation card must say which playlist or track it changes, in words the
user knows. Each function here resolves ids to names for one user, and refuses
an id that is not in that user's library, so a card never proposes a change that
can't happen.

Names are library text. :func:`quoted` marks them as user data, because the
description of a proposal is also read by the model, now and again after the user
confirms. The event boundary strips the marks before the card renders.
"""

from collections.abc import Awaitable, Callable, Iterable, Sequence
from uuid import UUID

from src.application.chat.dispatchers._common import plural
from src.application.chat.protocols import ToolContext
from src.application.chat.user_data import wrap
from src.application.runner import execute_use_case
from src.application.use_cases._shared.connector_catalog import (
    default_connector_catalog,
)
from src.application.use_cases._shared.mapping_guard import require_owned_mapping
from src.application.use_cases._shared.playlist_resolver import require_playlist_link
from src.domain.entities.playlist import ConnectorPlaylist, Playlist
from src.domain.entities.playlist_assignment import PlaylistAssignment
from src.domain.entities.playlist_link import PlaylistLink
from src.domain.entities.tag import normalize_tag
from src.domain.entities.track import ConnectorTrack, Track
from src.domain.entities.workflow import Workflow
from src.domain.exceptions import NotFoundError, ToolExecutionError
from src.domain.repositories.uow import UnitOfWorkProtocol

FORCED_FETCH = "They are fetched again even if nothing changed"

# Names to spell out before a card says how many more there are.
_NAME_LIMIT = 5


def quoted(name: str) -> str:
    """A name for a card: in quotation marks, and marked as user data."""
    return f"“{wrap(name)}”"


def track_label(track: Track | ConnectorTrack) -> str:
    """A track as title and artists."""
    return f"{quoted(track.title)} by {wrap(track.artists_display)}"


def name_lines(names: Sequence[str]) -> list[str]:
    """One line for each name, and one for how many are left out."""
    lines = list(names[:_NAME_LIMIT])
    if (rest := len(names) - _NAME_LIMIT) > 0:
        lines.append(f"and {rest} more")
    return lines


def connector_label(name: str) -> str:
    """The name a service gives itself, such as Last.fm."""
    try:
        return default_connector_catalog().describe(name).display_name
    except ValueError as e:
        raise ToolExecutionError(str(e)) from e


def direction_text(direction: str, service: str) -> str:
    """Which side of a sync link changes the other."""
    if direction == "push":
        return f"Changes in Mixd go to {service}"
    return f"Changes in {service} come to Mixd"


async def _read[T](
    ctx: ToolContext, fetch: Callable[[UnitOfWorkProtocol], Awaitable[T | None]]
) -> T:
    """Read one thing for the user, or refuse with a message the model can use."""

    async def _run(uow: UnitOfWorkProtocol) -> T:
        async with uow:
            found = await fetch(uow)
            if found is None:
                raise NotFoundError("not found")
            return found

    try:
        return await execute_use_case(_run, user_id=ctx.user_id)
    except (NotFoundError, ValueError) as e:
        raise ToolExecutionError(
            f"Nothing was proposed: {e}. Look the id up again with the matching "
            "query tool; never guess it."
        ) from e


def _refuse_missing(kind: str, missing: Iterable[object]) -> None:
    if ids := ", ".join(str(item) for item in missing):
        raise NotFoundError(f"no {kind} with id {ids}")


async def load_playlist(ctx: ToolContext, playlist_id: UUID) -> Playlist:
    return await _read(
        ctx,
        lambda uow: uow.get_playlist_repository().get_playlist_by_id(
            playlist_id, user_id=ctx.user_id
        ),
    )


async def load_tracks(ctx: ToolContext, track_ids: Sequence[UUID]) -> list[Track]:
    """The user's tracks, in the order of the ids."""

    async def _fetch(uow: UnitOfWorkProtocol) -> list[Track]:
        repo = uow.get_track_repository()
        owned = await repo.find_owned_ids(track_ids, user_id=ctx.user_id)
        _refuse_missing("track", (id_ for id_ in track_ids if id_ not in owned))
        tracks = await repo.find_tracks_by_ids(list(owned))
        return [tracks[id_] for id_ in track_ids]

    return await _read(ctx, _fetch)


async def load_track(ctx: ToolContext, track_id: UUID) -> Track:
    [track] = await load_tracks(ctx, [track_id])
    return track


async def load_artist_name(ctx: ToolContext, artist_id: UUID) -> str:
    async def _fetch(uow: UnitOfWorkProtocol) -> str:
        artist = await uow.get_artist_repository().get_artist_by_id(
            artist_id, user_id=ctx.user_id
        )
        if artist is None:
            raise NotFoundError(f"no artist with id {artist_id}")
        return artist.name

    return await _read(ctx, _fetch)


async def load_workflow(
    ctx: ToolContext, workflow_id: UUID, *, version: int | None = None
) -> Workflow:
    """The user's workflow. With ``version``, also check that it has that one."""

    async def _fetch(uow: UnitOfWorkProtocol) -> Workflow:
        workflow = await uow.get_workflow_repository().get_workflow_by_id(
            workflow_id, user_id=ctx.user_id
        )
        if version is not None:
            await uow.get_workflow_version_repository().get_version(
                workflow_id, version
            )
        return workflow

    return await _read(ctx, _fetch)


async def require_schedule(
    ctx: ToolContext, workflow_id: UUID | None, sync_target: str | None
) -> None:
    """Refuse when the target has no schedule."""

    async def _fetch(uow: UnitOfWorkProtocol) -> bool:
        schedule = await uow.get_schedule_repository().get_for_target(
            user_id=ctx.user_id, workflow_id=workflow_id, sync_target=sync_target
        )
        if schedule is None:
            raise NotFoundError("this target has no schedule")
        return True

    _ = await _read(ctx, _fetch)


async def count_tagged(ctx: ToolContext, tag: str) -> str:
    """How many tracks carry a tag, in words. Refuses a tag that no track has."""

    async def _fetch(uow: UnitOfWorkProtocol) -> int:
        name = normalize_tag(tag)
        rows = await uow.get_tag_repository().list_tags(
            user_id=ctx.user_id, query=name, limit=1_000
        )
        counts = {found: count for found, count, _last_used in rows}
        if name not in counts:
            raise NotFoundError(f"no track has the tag {wrap(tag)}")
        return counts[name]

    count = await _read(ctx, _fetch)
    return f"{count:,} track{plural(count)}"


async def load_link(ctx: ToolContext, link_id: UUID) -> tuple[PlaylistLink, str]:
    """A sync link, and its two playlists in words."""

    async def _fetch(uow: UnitOfWorkProtocol) -> tuple[PlaylistLink, str]:
        link = await require_playlist_link(link_id, uow, user_id=ctx.user_id)
        playlist = await uow.get_playlist_repository().get_playlist_by_id(
            link.playlist_id, user_id=ctx.user_id
        )
        return link, playlist.name

    link, name = await _read(ctx, _fetch)
    service = connector_label(link.connector_name)
    remote = link.connector_playlist_name
    other = f"{quoted(remote)} on {service}" if remote else service
    return link, f"{quoted(name)} and {other}"


async def load_mapping(
    ctx: ToolContext, mapping_id: UUID, track_id: UUID
) -> ConnectorTrack:
    """The service track that a mapping on ``track_id`` points at."""

    async def _fetch(uow: UnitOfWorkProtocol) -> ConnectorTrack | None:
        repo = uow.get_connector_repository()
        mapping = await require_owned_mapping(
            repo, mapping_id, track_id, user_id=ctx.user_id
        )
        return await repo.get_connector_track_by_id(mapping.connector_track_id)

    return await _read(ctx, _fetch)


async def load_review(ctx: ToolContext, review_id: UUID) -> tuple[str, str]:
    """The service track and the library track that a review would match."""

    async def _fetch(uow: UnitOfWorkProtocol) -> tuple[str, str]:
        review = await uow.get_match_review_repository().get_review_by_id(
            review_id, user_id=ctx.user_id
        )
        if review is None:
            raise NotFoundError(f"no match review with id {review_id}")
        track = await uow.get_track_repository().get_track_by_id(
            review.track_id, user_id=ctx.user_id
        )
        source = quoted(review.connector_track_title)
        if review.connector_track_artists:
            source += f" by {wrap(', '.join(review.connector_track_artists))}"
        service = connector_label(review.connector_name)
        return f"{source} on {service}", track_label(track)

    return await _read(ctx, _fetch)


async def load_rejection(
    ctx: ToolContext, connector_track_id: UUID, track_id: UUID
) -> tuple[ConnectorTrack, Track]:
    """The two sides of a match that the user rejected."""

    async def _fetch(uow: UnitOfWorkProtocol) -> tuple[ConnectorTrack, Track] | None:
        rejected = await uow.get_resolution_negative_repository().list_negatives(
            user_id=ctx.user_id,
            kind="rejected",
            connector_track_ids=[connector_track_id],
        )
        if not any(row.track_id == track_id for row in rejected):
            raise NotFoundError("no rejection for that pair of tracks")
        source = await uow.get_connector_repository().get_connector_track_by_id(
            connector_track_id
        )
        track = await uow.get_track_repository().get_track_by_id(
            track_id, user_id=ctx.user_id
        )
        return None if source is None else (source, track)

    return await _read(ctx, _fetch)


async def _names_for_user(
    uow: UnitOfWorkProtocol, ctx: ToolContext, playlists: Sequence[ConnectorPlaylist]
) -> dict[UUID, str]:
    """What to call each cached service playlist, by its id.

    The cache is one for all users and has no owner. The name shows only when the
    playlist is public, or when this user has a link or an assignment to it.
    Otherwise the user sees the identifier.
    """
    hidden = [p for p in playlists if not p.is_public]
    links = uow.get_playlist_link_repository()
    linked = {
        (link.connector_name, link.connector_playlist_identifier)
        for service in {p.connector_name for p in hidden}
        for link in await links.list_by_user_connector(ctx.user_id, service)
    }
    rules = uow.get_playlist_assignment_repository()
    assigned = await rules.list_for_connector_playlist_ids(
        [p.id for p in hidden], user_id=ctx.user_id
    )

    def _is_known(p: ConnectorPlaylist) -> bool:
        key = (p.connector_name, p.connector_playlist_identifier)
        return p.is_public or key in linked or bool(assigned.get(p.id))

    return {
        p.id: p.name if _is_known(p) else p.connector_playlist_identifier
        for p in playlists
    }


async def load_connector_playlist(
    ctx: ToolContext, connector_playlist_id: UUID
) -> tuple[ConnectorPlaylist, str]:
    """A cached service playlist, and what to call it for this user."""

    async def _fetch(uow: UnitOfWorkProtocol) -> tuple[ConnectorPlaylist, str]:
        found = await uow.get_connector_playlist_repository().find_by_ids([
            connector_playlist_id
        ])
        if not found:
            raise NotFoundError(
                f"no connector playlist with id {connector_playlist_id}"
            )
        [playlist] = found
        return playlist, (await _names_for_user(uow, ctx, found))[playlist.id]

    return await _read(ctx, _fetch)


def assignment_text(action_type: str, action_value: str) -> str:
    """What an assignment does to each track of its playlist."""
    if action_type == "add_tag":
        return f"tags its tracks with {quoted(action_value)}"
    return f"sets its tracks to {wrap(action_value)}"


async def connector_playlist_names(
    ctx: ToolContext, connector: str, identifiers: Sequence[str]
) -> list[str]:
    """Service playlists by name, in the order of the identifiers.

    One that is not in the cache keeps its identifier: only the service knows
    whether it exists, and that is a call for after the user confirms.
    """

    async def _fetch(uow: UnitOfWorkProtocol) -> dict[str, str]:
        found = await uow.get_connector_playlist_repository().find_by_identifiers(
            connector, identifiers
        )
        names = await _names_for_user(uow, ctx, found)
        return {p.connector_playlist_identifier: names[p.id] for p in found}

    names = await _read(ctx, _fetch)
    return [quoted(names.get(item, item)) for item in identifiers]


async def load_assignments(
    ctx: ToolContext, assignment_ids: Sequence[UUID]
) -> list[tuple[PlaylistAssignment, ConnectorPlaylist]]:
    """The user's assignments, each with its service playlist."""

    async def _fetch(
        uow: UnitOfWorkProtocol,
    ) -> list[tuple[PlaylistAssignment, ConnectorPlaylist]]:
        rows = await uow.get_playlist_assignment_repository().list_for_ids(
            assignment_ids, user_id=ctx.user_id
        )
        by_id = {row.id: row for row in rows}
        _refuse_missing("assignment", (i for i in assignment_ids if i not in by_id))
        found = await uow.get_connector_playlist_repository().find_by_ids([
            row.connector_playlist_id for row in rows
        ])
        playlists = {playlist.id: playlist for playlist in found}
        return [
            (by_id[i], playlists[by_id[i].connector_playlist_id])
            for i in assignment_ids
        ]

    return await _read(ctx, _fetch)
