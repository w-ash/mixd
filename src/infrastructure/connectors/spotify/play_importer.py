"""Spotify-specific play importer implementing connector-only ingestion.

Contains all Spotify import logic: personal-data export file parsing and
conversion to connector plays for deferred resolution.
"""

from datetime import datetime
from typing import override

from src.config import get_logger
from src.domain.entities import ConnectorTrackPlay
from src.domain.entities.progress import ProgressEmitter
from src.domain.repositories.play import (
    PlayImporterProtocol,
    PlayImportRequest,
)
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.connectors.spotify.personal_data import (
    SpotifyPlayRecord,
    parse_spotify_personal_data,
)
from src.infrastructure.services.base_play_importer import BasePlayImporter

logger = get_logger(__name__)


class SpotifyPlayImporter(BasePlayImporter[SpotifyPlayRecord], PlayImporterProtocol):
    """Spotify play importer for personal-data export files.

    Implements PlayImporterProtocol for use with the generic
    PlayImportOrchestrator. Ingests connector plays only; canonical resolution
    is the resolver's job (two-phase import).
    """

    operation_name: str

    def __init__(self) -> None:
        """Initialize Spotify play importer for connector-only ingestion."""
        self.operation_name = "Spotify Connector Play Import"

    @override
    async def _fetch_data(
        self,
        request: PlayImportRequest,
        *,
        uow: UnitOfWorkProtocol,
        user_id: str,
        batch_id: str,
        import_timestamp: datetime,
        progress_emitter: ProgressEmitter | None = None,
        operation_id: str | None = None,
    ) -> list[SpotifyPlayRecord]:
        """Fetch and parse a Spotify JSON export file."""
        _ = uow, user_id, batch_id, import_timestamp, progress_emitter, operation_id
        file_path = request.file
        if file_path is None:
            raise ValueError("This importer reads an export file")

        if not file_path.exists():
            raise FileNotFoundError(f"Spotify export file not found: {file_path}")

        if not file_path.is_file():
            raise ValueError(f"Path is not a file: {file_path}")

        logger.info(f"📁 Parsing Spotify export file: {file_path}")

        try:
            raw_records = parse_spotify_personal_data(file_path)
            logger.info(
                "Parsed Spotify export",
                file_path=str(file_path),
                count=len(raw_records),
            )
        except Exception as e:
            logger.error(
                "Failed to parse Spotify export file",
                file_path=str(file_path),
                error=str(e),
            )
            raise

        logger.info(f"Parsed {len(raw_records)} records from Spotify file: {file_path}")
        return raw_records

    @override
    async def _process_data(
        self,
        raw_data: list[SpotifyPlayRecord],
        *,
        user_id: str,
        batch_id: str,
        import_timestamp: datetime,
    ) -> list[ConnectorTrackPlay]:
        """Process raw Spotify records into ConnectorTrackPlay objects."""
        return [
            _ledger_row(
                record,
                user_id=user_id,
                import_timestamp=import_timestamp,
                import_batch_id=batch_id,
            )
            for record in raw_data
        ]

    @override
    async def _handle_checkpoints(
        self,
        raw_data: list[SpotifyPlayRecord],
        request: PlayImportRequest,
        uow: UnitOfWorkProtocol,
        *,
        user_id: str,
    ) -> None:
        """No-op: Spotify imports are file-based, so checkpoints don't apply."""


def _ledger_row(
    record: SpotifyPlayRecord,
    *,
    user_id: str,
    import_timestamp: datetime,
    import_batch_id: str,
) -> ConnectorTrackPlay:
    """The ledger row of one line of the export."""
    return ConnectorTrackPlay(
        artist_name=record.artist_name,
        track_name=record.track_name,
        played_at=record.timestamp,
        service="spotify",
        user_id=user_id,
        connector_track_identifier=record.track_uri
        or f"{record.artist_name}::{record.track_name}",
        album_name=record.album_name,
        ms_played=record.ms_played,
        service_metadata={
            "track_uri": record.track_uri,
            "platform": record.platform,
            "country": record.country,
            "reason_start": record.reason_start,
            "reason_end": record.reason_end,
            "shuffle": record.shuffle,
            "skipped": record.skipped,
            "offline": record.offline,
            "incognito_mode": record.incognito_mode,
        },
        import_timestamp=import_timestamp,
        import_source="spotify_export",
        import_batch_id=import_batch_id,
        raw_data={
            "original_spotify_record": {
                "timestamp": record.timestamp.isoformat(),
                "track_uri": record.track_uri,
                "track_name": record.track_name,
                "artist_name": record.artist_name,
                "album_name": record.album_name,
                "ms_played": record.ms_played,
            }
        },
    )
