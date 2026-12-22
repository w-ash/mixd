"""The names on a confirmation card stay inside the tenant.

Service playlists are cached once for everybody, with no owner. A card must not
turn an identifier that somebody guessed into the name of a private playlist.
"""

from uuid import UUID

import httpx2
import pytest

from src.application.chat.dispatchers._targets import (
    connector_playlist_names,
    load_connector_playlist,
)
from src.application.chat.protocols import ToolContext
from src.application.chat.user_data import strip_tags
from src.application.runner import execute_use_case
from src.domain.entities.playlist_assignment import PlaylistAssignment
from src.domain.entities.playlist_link import PlaylistLink
from src.domain.repositories.uow import UnitOfWorkProtocol
from tests.fixtures import make_connector_playlist, make_playlist

_OWNER = ToolContext(user_id="owner")
_STRANGER = ToolContext(user_id="stranger")


async def _cache(identifier: str, name: str, *, is_public: bool = False) -> UUID:
    async def _save(uow: UnitOfWorkProtocol) -> UUID:
        async with uow:
            [saved] = await uow.get_connector_playlist_repository().bulk_upsert_models([
                make_connector_playlist(
                    connector_playlist_identifier=identifier,
                    name=name,
                    is_public=is_public,
                )
            ])
            await uow.commit()
            return saved.id

    return await execute_use_case(_save, user_id="owner")


async def _link(uow: UnitOfWorkProtocol, _cached: UUID) -> None:
    playlist = await uow.get_playlist_repository().save_playlist(
        make_playlist(user_id="owner", tracks=[])
    )
    link = PlaylistLink(
        playlist_id=playlist.id,
        connector_name="spotify",
        connector_playlist_identifier="private-1",
    )
    await uow.get_playlist_link_repository().create_link(link, user_id="owner")


async def _assign(uow: UnitOfWorkProtocol, cached: UUID) -> None:
    rule = PlaylistAssignment(
        user_id="owner",
        connector_playlist_id=cached,
        action_type="add_tag",
        action_value="gym",
    )
    await uow.get_playlist_assignment_repository().create_assignments(
        [rule], user_id="owner"
    )


async def _names(ctx: ToolContext, identifier: str, cached: UUID) -> set[str]:
    """What a card can call the playlist, by both ways to look it up."""
    [listed] = await connector_playlist_names(ctx, "spotify", [identifier])
    _playlist, name = await load_connector_playlist(ctx, cached)
    return {strip_tags(listed).strip("“”"), name}


@pytest.mark.parametrize("relate", [_link, _assign])
async def test_only_a_user_with_a_tie_to_a_private_playlist_sees_its_name(
    client: httpx2.AsyncClient, relate
) -> None:
    cached = await _cache("private-1", "Songs for Anna")
    assert await _names(_OWNER, "private-1", cached) == {"private-1"}

    async def _run(uow: UnitOfWorkProtocol) -> None:
        async with uow:
            await relate(uow, cached)
            await uow.commit()

    await execute_use_case(_run, user_id="owner")

    assert await _names(_OWNER, "private-1", cached) == {"Songs for Anna"}
    assert await _names(_STRANGER, "private-1", cached) == {"private-1"}


async def test_everybody_sees_the_name_of_a_public_playlist(
    client: httpx2.AsyncClient,
) -> None:
    cached = await _cache("public-1", "Today's Top Hits", is_public=True)

    assert await _names(_STRANGER, "public-1", cached) == {"Today's Top Hits"}
