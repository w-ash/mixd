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
    descriptors_with,
)
from src.application.use_cases._shared.mapping_guard import require_owned_mapping
from src.application.use_cases._shared.playlist_resolver import require_playlist_link
from src.application.use_cases._shared.sync_targets import SyncTargetSpec
from src.application.use_cases.export_likes import count_exports
from src.application.use_cases.preview_playlist_assignments import (
    PreviewPlaylistAssignmentsCommand,
    PreviewPlaylistAssignmentsResult,
    PreviewPlaylistAssignmentsUseCase,
)
from src.application.workflows.nodes.config_accessors import (
    cfg_bool,
    cfg_str_or_none,
)
from src.domain.entities.playlist import ConnectorPlaylistLabel, Playlist
from src.domain.entities.playlist_assignment import PlaylistAssignment
from src.domain.entities.playlist_link import PlaylistLink
from src.domain.entities.shared import JsonDict
from src.domain.entities.tag import normalize_tag
from src.domain.entities.track import ConnectorTrack, Track
from src.domain.entities.workflow import Workflow, WorkflowDef, WorkflowVersion
from src.domain.exceptions import (
    NotFoundError,
    PlaylistNotEditableError,
    ToolExecutionError,
)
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


def direction_text(direction: str, connector: str) -> str:
    """Which side of a sync link changes the other.

    Raises:
        ToolExecutionError: If the link is to push to a service that can't edit a
            playlist. A card never proposes what can't happen.
    """
    service = connector_label(connector)
    if direction != "push":
        return f"Changes in {service} come to Mixd"
    if (
        "playlist_sync"
        not in default_connector_catalog().describe(connector).capabilities
    ):
        raise ToolExecutionError(str(PlaylistNotEditableError(service)))
    return f"Changes in Mixd go to {service}"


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


async def load_workflow(ctx: ToolContext, workflow_id: UUID) -> Workflow:
    """The user's workflow."""

    async def _fetch(uow: UnitOfWorkProtocol) -> Workflow:
        return await uow.get_workflow_repository().get_workflow_by_id(
            workflow_id, user_id=ctx.user_id
        )

    return await _read(ctx, _fetch)


async def load_workflow_version(
    ctx: ToolContext, workflow_id: UUID, version: int
) -> tuple[Workflow, WorkflowVersion]:
    """The user's workflow, and one of its saved versions."""

    async def _fetch(uow: UnitOfWorkProtocol) -> tuple[Workflow, WorkflowVersion]:
        workflow = await uow.get_workflow_repository().get_workflow_by_id(
            workflow_id, user_id=ctx.user_id
        )
        saved = await uow.get_workflow_version_repository().get_version(
            workflow_id, version
        )
        return workflow, saved

    return await _read(ctx, _fetch)


def public_playlist_warning(definition: WorkflowDef) -> JsonDict:
    """The ``warning`` of a card for a workflow that makes a public playlist, or nothing.

    Such a playlist shows the user's name to others, and it can be for good. The
    steps are read as the run reads them.
    """
    asked = {
        cfg_str_or_none(task.config, "connector")
        for task in definition.tasks
        if task.type == "destination.create_playlist"
        and cfg_bool(task.config, "public")
    }
    lines = [
        f"This workflow makes a public playlist on {service.display_name}."
        f" {service.public_playlist_note}"
        for service in descriptors_with("playlist_export")
        if service.name in asked and service.public_playlist_note is not None
    ]
    return {"warning": " ".join(lines)} if lines else {}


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


async def likes_to_change(ctx: ToolContext, spec: SyncTargetSpec) -> list[str]:
    """The lines that say how many likes a sync would send and take back now, if any."""
    if spec.kind != "likes_export":
        return []
    service = spec.service
    to_send, to_take_back = await _read(
        ctx, lambda uow: count_exports([service], uow, user_id=ctx.user_id)
    )
    waiting, unwanted = to_send[service], to_take_back[service]
    lines = [f"{waiting:,} like{plural(waiting)} to send"]
    if unwanted:
        lines.append(
            f"{unwanted:,} like{plural(unwanted)} to take back, because the song was"
            " rated lower"
        )
    return lines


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


async def load_connector_playlist(
    ctx: ToolContext, connector_playlist_id: UUID
) -> tuple[str, str]:
    """The service and the name of a playlist that the user has seen.

    All users share the cache, so any other playlist is refused as unknown.
    """

    async def _fetch(uow: UnitOfWorkProtocol) -> tuple[str, str]:
        labels = await uow.get_connector_playlist_repository().get_labels(
            [connector_playlist_id], user_id=ctx.user_id
        )
        label = labels.get(connector_playlist_id)
        if label is None or label.name is None:
            raise NotFoundError(
                f"no connector playlist with id {connector_playlist_id}"
            )
        return label.connector_name, label.name

    return await _read(ctx, _fetch)


async def load_replaced_rules(
    ctx: ToolContext, playlist_ids: Sequence[UUID], rating: str
) -> PreviewPlaylistAssignmentsResult:
    """The rating rules that a new one would replace, and how many songs they rated."""
    command = PreviewPlaylistAssignmentsCommand(ctx.user_id, playlist_ids, rating)
    try:
        return await execute_use_case(
            lambda uow: PreviewPlaylistAssignmentsUseCase().execute(command, uow),
            user_id=ctx.user_id,
        )
    except ValueError as exc:
        raise ToolExecutionError(str(exc)) from exc


def assignment_text(action_type: str, action_value: str) -> str:
    """What an assignment does to each track of its playlist."""
    if action_type == "add_tag":
        return f"tags its tracks with {quoted(action_value)}"
    return f"sets its tracks to {wrap(action_value)}"


async def connector_playlist_names(
    ctx: ToolContext, connector: str, identifiers: Sequence[str]
) -> list[str]:
    """Service playlists by name, in the order of the identifiers.

    One that the user has not seen keeps its identifier: only the service knows
    whether the user may open it, and that is a call for after the user confirms.
    """

    async def _fetch(uow: UnitOfWorkProtocol) -> dict[str, str]:
        return await uow.get_connector_playlist_repository().find_seen_names(
            connector, identifiers, user_id=ctx.user_id
        )

    names = await _read(ctx, _fetch)
    return [quoted(names.get(item, item)) for item in identifiers]


async def load_assignments(
    ctx: ToolContext, assignment_ids: Sequence[UUID], *, with_removed: bool = False
) -> list[tuple[PlaylistAssignment, ConnectorPlaylistLabel]]:
    """The user's assignments, each with what to call its service playlist.

    An assignment stays when the user loses the playlist.
    """

    async def _fetch(
        uow: UnitOfWorkProtocol,
    ) -> list[tuple[PlaylistAssignment, ConnectorPlaylistLabel]]:
        rows = await uow.get_playlist_assignment_repository().list_for_ids(
            assignment_ids, user_id=ctx.user_id, with_removed=with_removed
        )
        by_id = {row.id: row for row in rows}
        _refuse_missing("assignment", (i for i in assignment_ids if i not in by_id))
        labels = await uow.get_connector_playlist_repository().get_labels(
            [row.connector_playlist_id for row in rows], user_id=ctx.user_id
        )
        return [
            (by_id[i], labels[by_id[i].connector_playlist_id]) for i in assignment_ids
        ]

    return await _read(ctx, _fetch)
