"""Use case for relinking a connector mapping to a different canonical track.

Moves a mapping from its current track to a new target track, updating
origin to manual_override so automated re-ingestion won't undo the change.
Handles primary mapping reassignment on both old and new tracks.
"""

from uuid import UUID

from attrs import define

from src.application.use_cases._shared.album_placement import replace_tracks
from src.application.use_cases._shared.mapping_guard import require_owned_mapping
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class RelinkConnectorTrackCommand:
    """Parameters for relinking a mapping to a different track."""

    user_id: str
    mapping_id: UUID
    new_track_id: UUID
    current_track_id: UUID


@define(frozen=True, slots=True)
class RelinkConnectorTrackResult:
    """Result of a successful relink operation."""

    old_track_id: UUID
    new_track_id: UUID


@define(slots=True)
class RelinkConnectorTrackUseCase:
    """Move a connector mapping from one canonical track to another."""

    async def execute(
        self, command: RelinkConnectorTrackCommand, uow: UnitOfWorkProtocol
    ) -> RelinkConnectorTrackResult:
        """Execute the relink operation.

        Raises:
            NotFoundError: If mapping or target track doesn't exist.
            ValueError: If self-relink or track_id mismatch (URL tamper guard).
        """
        async with uow:
            connector_repo = uow.get_connector_repository()
            track_repo = uow.get_track_repository()
            # Before any row: an import holds this lock while it writes tracks
            # and albums, and so does this.
            await track_repo.acquire_ingest_lock(command.user_id)

            # 1. Fetch and validate mapping (existence + URL tamper guard)
            mapping = await require_owned_mapping(
                connector_repo,
                command.mapping_id,
                command.current_track_id,
                user_id=command.user_id,
            )

            if command.new_track_id == mapping.track_id:
                raise ValueError("Cannot relink mapping to the same track")

            # 2. Target track must exist
            await track_repo.get_track_by_id(
                command.new_track_id, user_id=command.user_id
            )

            old_track_id = mapping.track_id
            connector_name = mapping.connector_name

            # 3. Move the mapping (resets is_primary to False). ``user_id`` is
            # redundant with the ``require_owned_mapping`` check above and is
            # passed anyway: the repository's own WHERE clause is the isolation,
            # and RLS is only its backstop.
            await connector_repo.update_mapping_track(
                command.mapping_id,
                command.new_track_id,
                "manual_override",
                user_id=command.user_id,
            )

            # 4. Old track: promote next primary, if any mapping remains
            await connector_repo.ensure_primary_for_connector(
                old_track_id, connector_name
            )

            # 5. New track: promote highest-confidence mapping if no primary
            await connector_repo.ensure_primary_for_connector(
                command.new_track_id, connector_name
            )

            # 6. The record leaves with the album it states
            await replace_tracks(
                uow,
                from_track=old_track_id,
                to_track=command.new_track_id,
                record_id=mapping.connector_track_id,
                user_id=command.user_id,
            )

            await uow.commit()
            return RelinkConnectorTrackResult(
                old_track_id=old_track_id, new_track_id=command.new_track_id
            )
