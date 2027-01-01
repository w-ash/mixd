"""Where a user opens a song or a playlist at its service."""

from collections.abc import Mapping, Sequence
from typing import Final
from uuid import UUID

from attrs import define

from src.application.use_cases._shared.connector_catalog import (
    default_connector_catalog,
)
from src.domain.entities.playlist_link import PlaylistLink
from src.domain.entities.shared import JsonValue
from src.domain.repositories.uow import UnitOfWorkProtocol

# What an address has in place of the country of the user's account.
_COUNTRY: Final = "/*"


@define(frozen=True, slots=True)
class PlaylistPlace:
    """How to get to a playlist at its service: by a link, or else in words."""

    open_url: str | None = None
    open_hint: str | None = None


async def in_users_country(
    urls: Mapping[str, str | None],
    service: str,
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
) -> dict[str, str | None]:
    """Complete the addresses whose service has a catalog for each country.

    An id of one country can lead nowhere in another, so there is no address where the
    country is not known.
    """
    if not any(url and _COUNTRY in url for url in urls.values()):
        return dict(urls)
    connection = await uow.get_connection_provider().connection(service, user_id)
    country = connection.country
    return {
        key: (url.replace(_COUNTRY, f"/{country}", 1) if country else None)
        if url and _COUNTRY in url
        else url
        for key, url in urls.items()
    }


async def find_playlists(
    service: str,
    identifiers: Sequence[str],
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
) -> dict[str, PlaylistPlace]:
    """How to open each of a service's playlists, as far as mixd has read them."""
    stored = await uow.get_connector_playlist_repository().get_raw_metadata(
        service, identifiers, user_id=user_id
    )
    return await places_of(
        service, {i: stored.get(i, {}) for i in identifiers}, uow, user_id=user_id
    )


async def places_of(
    service: str,
    playlists: Mapping[str, Mapping[str, JsonValue]],
    uow: UnitOfWorkProtocol,
    *,
    user_id: str,
) -> dict[str, PlaylistPlace]:
    """How to open playlists whose ``raw_metadata`` the caller has, by identifier."""
    catalog = default_connector_catalog()
    addresses = {
        i: catalog.playlist_url(service, i, raw) for i, raw in playlists.items()
    }
    urls = await in_users_country(addresses, service, uow, user_id=user_id)
    connector = uow.get_service_connector_provider().describe(service)
    hint = connector.playlist_without_link
    return {
        # The hint says why there is no address, not that the country isn't known.
        identifier: PlaylistPlace(
            open_url=urls[identifier], open_hint=None if address else hint
        )
        for identifier, address in addresses.items()
    }


async def find_linked_playlists(
    links: Sequence[PlaylistLink], uow: UnitOfWorkProtocol, *, user_id: str
) -> dict[UUID, PlaylistPlace]:
    """How to open the playlist at the service end of each link, by the link's id."""
    places: dict[UUID, PlaylistPlace] = {}
    for service in sorted({link.connector_name for link in links}):
        there = [link for link in links if link.connector_name == service]
        found = await find_playlists(
            service,
            [link.connector_playlist_identifier for link in there],
            uow,
            user_id=user_id,
        )
        places |= {link.id: found[link.connector_playlist_identifier] for link in there}
    return places
