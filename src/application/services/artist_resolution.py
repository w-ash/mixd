"""Mint canonical artists from the ids a connector payload already carries.

The import-path half of artist identity, as the application sees it: every
connector track ingested carries the service's own artist ids on its
credits, and this service hands those credits to the unit of work's artist
minter, which does the walk. Same transaction as the track write, zero
network — an import never waits on MusicBrainz.
"""

from collections.abc import Mapping, Sequence

from attrs import Factory, define

from src.config import create_matching_config
from src.domain.entities import ConnectorTrack, Track
from src.domain.matching.artist_resolution import ArtistCreditSource
from src.domain.matching.config import MatchingConfig
from src.domain.repositories.minting import MintSummary
from src.domain.repositories.uow import UnitOfWorkProtocol


@define(frozen=True, slots=True)
class ArtistResolutionService:
    """Resolve credited artists to canonical artists from connector ids.

    ``evaluator_config`` prices every decision through the artist planner —
    injected so a test can pin thresholds without reaching into settings.
    """

    evaluator_config: MatchingConfig = Factory(create_matching_config)

    def needs_pass(
        self,
        connector: str,
        tracks: Sequence[ConnectorTrack],
        uow: UnitOfWorkProtocol,
        *,
        canonicals: Mapping[str, Track],
    ) -> bool:
        """Whether any payload names an artist its canonical still lacks."""
        return uow.get_artist_minter().needs_pass(
            connector, _credit_sources(tracks), canonicals
        )

    async def ingest(
        self,
        connector: str,
        tracks: Sequence[ConnectorTrack],
        uow: UnitOfWorkProtocol,
        *,
        user_id: str,
        canonicals: Mapping[str, Track],
    ) -> MintSummary:
        """Mint from a batch of connector payloads.

        ``canonicals`` maps each payload's connector track identifier to the
        canonical track it resolved to, so the credits that named an artist
        can be filled on it. Runs inside the caller's transaction; the
        caller commits.
        """
        return await uow.get_artist_minter().mint(
            connector,
            _credit_sources(tracks),
            canonicals,
            user_id=user_id,
            config=self.evaluator_config,
        )


def _credit_sources(tracks: Sequence[ConnectorTrack]) -> list[ArtistCreditSource]:
    return [
        ArtistCreditSource(track.connector_track_identifier, track.artists)
        for track in tracks
    ]


__all__ = ["ArtistResolutionService"]
