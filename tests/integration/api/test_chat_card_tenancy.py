"""The names on a confirmation card stay inside the tenant.

Service playlists are cached once for everybody. A card must not turn an
identifier that somebody guessed into the name of another user's playlist.
"""

from uuid import UUID

import pytest

from src.application.chat.dispatchers._targets import (
    connector_playlist_names,
    load_assignments,
    load_connector_playlist,
)
from src.application.chat.protocols import ToolContext
from src.application.chat.user_data import strip_tags
from src.application.runner import execute_use_case
from src.application.use_cases.create_playlist_assignment import (
    run_create_playlist_assignment,
)
from src.domain.exceptions import ToolExecutionError
from src.domain.repositories.uow import UnitOfWorkProtocol
from tests.fixtures import make_connector_playlist

_OWNER = ToolContext(user_id="owner")
_STRANGER = ToolContext(user_id="stranger")

pytestmark = pytest.mark.usefixtures("empty_database")


async def _list_as_owner(*, is_public: bool = False) -> UUID:
    """The owner's account lists the playlist, without its tracks."""

    async def _save(uow: UnitOfWorkProtocol) -> UUID:
        async with uow:
            repo = uow.get_connector_playlist_repository()
            listed = make_connector_playlist(
                connector_playlist_identifier="sp-1",
                name="Songs for Anna",
                is_public=is_public,
            )
            await repo.replace_user_listing("spotify", [listed], user_id="owner")
            [row] = await repo.list_summaries_by_connector("spotify", user_id="owner")
            await uow.commit()
            assert row.id is not None
            return row.id

    return await execute_use_case(_save, user_id="owner")


async def _name_by_identifier(ctx: ToolContext) -> str:
    [name] = await connector_playlist_names(ctx, "spotify", ["sp-1"])
    return strip_tags(name)


# A public playlist of another user is a fact about that user's library too.
@pytest.mark.parametrize("is_public", [False, True])
async def test_only_a_user_who_has_seen_a_playlist_gets_its_name(
    is_public: bool,
) -> None:
    cached = await _list_as_owner(is_public=is_public)

    assert await _name_by_identifier(_OWNER) == "“Songs for Anna”"
    assert await load_connector_playlist(_OWNER, cached) == (
        "spotify",
        "Songs for Anna",
    )

    assert await _name_by_identifier(_STRANGER) == "“sp-1”"
    with pytest.raises(ToolExecutionError, match="no connector playlist") as refusal:
        await load_connector_playlist(_STRANGER, cached)
    assert "Anna" not in str(refusal.value)


async def test_a_rule_on_a_playlist_that_the_user_lost_goes_by_the_identifier() -> None:
    cached = await _list_as_owner()
    created = await run_create_playlist_assignment("owner", cached, "add_tag", "gym")
    rule_id = created.assignment.id

    async def _lose(uow: UnitOfWorkProtocol) -> None:
        async with uow:
            await uow.get_connector_playlist_repository().forget(
                "spotify", ["sp-1"], user_id="owner"
            )
            await uow.commit()

    [(_, playlist)] = await load_assignments(_OWNER, [rule_id])
    assert playlist.display_name == "Songs for Anna"

    await execute_use_case(_lose, user_id="owner")
    [(_, playlist)] = await load_assignments(_OWNER, [rule_id])
    assert (playlist.connector_name, playlist.display_name) == ("spotify", "sp-1")
