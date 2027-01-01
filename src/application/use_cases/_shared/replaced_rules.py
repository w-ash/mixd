"""The rating rules that a new one replaces, and the songs that still have their rating.

The preview counts these songs and the change rates them, so both ask here.
"""

from collections.abc import Collection, Sequence
from uuid import UUID

from attrs import define

from src.domain.entities.playlist import ConnectorPlaylistLabel
from src.domain.entities.playlist_assignment import PlaylistAssignment
from src.domain.entities.preference import PreferenceState
from src.domain.exceptions import NotFoundError
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class ReplacedRules:
    """Empty: the new rule replaces none."""

    rules: Sequence[PlaylistAssignment]
    # Each song once. It has its rating from these rules, and from no other.
    songs: Sequence[UUID]

    @property
    def ids(self) -> list[UUID]:
        return [rule.id for rule in self.rules]


async def require_seen_playlists(
    playlist_ids: Sequence[UUID], uow: UnitOfWorkProtocol, *, user_id: str
) -> dict[UUID, ConnectorPlaylistLabel]:
    """The name and service of each playlist.

    Raises:
        NotFoundError: If the user's account has not shown them one of the playlists.
    """
    labels = await uow.get_connector_playlist_repository().get_labels(
        playlist_ids, user_id=user_id
    )
    for playlist_id in playlist_ids:
        label = labels.get(playlist_id)
        if label is None or label.name is None:
            raise NotFoundError(f"Connector playlist {playlist_id} not found")
    return labels


async def find_replaced_rules(
    playlist_ids: Collection[UUID],
    rating: PreferenceState,
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
    for_update: bool = False,
) -> ReplacedRules:
    """What a rule that gives these playlists this rating replaces.

    ``for_update`` keeps the user's rules as they are until the transaction ends.
    """
    repo = uow.get_playlist_assignment_repository()
    replaced = [
        rule
        for rule in await repo.list_for_user(user_id=user_id, for_update=for_update)
        if rule.connector_playlist_id in playlist_ids
        and rule.action_type == "set_preference"
        and rule.action_value != rating
    ]
    songs = await repo.list_songs_rated_by([r.id for r in replaced], user_id=user_id)
    return ReplacedRules(replaced, songs)
