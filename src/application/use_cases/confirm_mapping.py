"""Record that the user checked a match and that it is right."""

from uuid import UUID

from attrs import define

from src.application.use_cases._shared.mapping_guard import require_owned_mapping
from src.domain.repositories.mapping import PrimaryCandidate
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class ConfirmMappingCommand:
    user_id: str
    mapping_id: UUID
    track_id: UUID


@define(slots=True)
class ConfirmMappingUseCase:
    """Pin a match to its track, as a match that the user made by hand."""

    async def execute(
        self, command: ConfirmMappingCommand, uow: UnitOfWorkProtocol
    ) -> None:
        """Confirm the match, and answer an open review that asks about the same pair.

        The match gets a new id, and stays the main one of its service if it was.
        One that is confirmed already stays as it is.

        Raises:
            NotFoundError: If the mapping doesn't exist.
            ValueError: If it is on another track (URL tamper guard).
        """
        async with uow:
            repo = uow.get_connector_repository()
            # Before any row: an import that runs now would match the record again.
            await uow.get_track_repository().acquire_ingest_lock(command.user_id)
            mapping = await require_owned_mapping(
                repo, command.mapping_id, command.track_id, user_id=command.user_id
            )
            _ = await repo.update_mapping_track(
                command.mapping_id,
                command.track_id,
                "manual_override",
                user_id=command.user_id,
            )
            if mapping.is_primary:
                _ = await repo.ensure_primaries(
                    [
                        PrimaryCandidate(
                            owner_id=command.track_id,
                            connector_name=mapping.connector_name,
                            connector_id=mapping.connector_track_id,
                        )
                    ],
                    mode="fill",
                )
            await uow.get_match_review_repository().accept_pending(
                command.track_id, mapping.connector_track_id, user_id=command.user_id
            )
            await uow.commit()
