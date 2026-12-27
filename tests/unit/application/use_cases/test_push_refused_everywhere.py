"""A push to a service that only takes new songs, on every path of a link.

Creating such a link is in ``test_create_playlist_link.py``.
"""

from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid7

import pytest

from src.application.use_cases.import_connector_playlist_as_canonical import (
    ImportConnectorPlaylistsAsCanonicalCommand,
    ImportConnectorPlaylistsAsCanonicalUseCase,
)
from src.application.use_cases.preview_playlist_sync import (
    PreviewPlaylistSyncCommand,
    PreviewPlaylistSyncUseCase,
)
from src.application.use_cases.sync_playlist_link import (
    SyncPlaylistLinkCommand,
    SyncPlaylistLinkUseCase,
)
from src.application.use_cases.update_playlist_link import (
    UpdatePlaylistLinkCommand,
    UpdatePlaylistLinkUseCase,
)
from src.domain.entities.playlist_link import PlaylistLink, SyncDirection
from src.domain.entities.shared import ConnectorPlaylistIdentifier
from src.domain.exceptions import PlaylistNotEditableError
from tests.fixtures import (
    make_mock_connector_provider,
    make_mock_metric_config,
    make_mock_uow,
)
from tests.fixtures.service_playlists import FakePlaylistService, RemotePlaylists

_LINK = PlaylistLink(
    playlist_id=uuid7(),
    connector_name="newfm",
    connector_playlist_identifier="p1",
    sync_direction=SyncDirection.PULL,
)


def _update(uow: MagicMock) -> Awaitable[object]:
    return UpdatePlaylistLinkUseCase().execute(
        UpdatePlaylistLinkCommand(
            user_id="u", link_id=_LINK.id, sync_direction=SyncDirection.PUSH
        ),
        uow,
    )


def _sync(uow: MagicMock) -> Awaitable[object]:
    return SyncPlaylistLinkUseCase().execute(
        SyncPlaylistLinkCommand(
            user_id="u", link_id=_LINK.id, direction_override=SyncDirection.PUSH
        ),
        uow,
    )


def _preview(uow: MagicMock) -> Awaitable[object]:
    return PreviewPlaylistSyncUseCase().execute(
        PreviewPlaylistSyncCommand(
            user_id="u", link_id=_LINK.id, direction_override=SyncDirection.PUSH
        ),
        uow,
    )


def _import(uow: MagicMock) -> Awaitable[object]:
    return ImportConnectorPlaylistsAsCanonicalUseCase(
        metric_config=make_mock_metric_config()
    ).execute(
        ImportConnectorPlaylistsAsCanonicalCommand(
            user_id="u",
            connector_name="newfm",
            connector_playlist_identifiers=[ConnectorPlaylistIdentifier("p1")],
            sync_direction=SyncDirection.PUSH,
        ),
        uow,
    )


@pytest.mark.parametrize("push", [_update, _sync, _preview, _import])
async def test_it_is_refused_and_leaves_no_trace(
    push: Callable[[MagicMock], Awaitable[object]],
):
    service = FakePlaylistService(RemotePlaylists({"p1": ["A"]}))
    uow = make_mock_uow(
        connector_provider=make_mock_connector_provider(
            service,
            name="newfm",
            capabilities=frozenset({"playlist_import", "playlist_export"}),
        )
    )
    links = uow.get_playlist_link_repository()
    links.get_link = AsyncMock(return_value=_LINK)
    uow.get_playlist_repository().is_owned_by.return_value = True

    with pytest.raises(PlaylistNotEditableError):
        await push(uow)

    assert service.asked == []
    uow.commit.assert_not_awaited()
    links.update_link_direction.assert_not_awaited()
    # A link that was never tried must not show a failed sync.
    links.update_sync_status.assert_not_awaited()
