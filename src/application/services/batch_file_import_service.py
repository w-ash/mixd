"""Batch file import orchestration service for processing multiple import files.

Handles the orchestration of importing multiple files sequentially, with file
archiving and error aggregation. Follows hexagonal architecture by keeping file
operations in the application layer and delegating actual import to use cases.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from attrs import define, field

from src.config import get_logger
from src.domain.entities import OperationResult
from src.domain.entities.progress import ProgressEmitter
from src.domain.repositories.play import PlayImportRequest

logger = get_logger(__name__)


class ImportExecutorProtocol(Protocol):
    """Protocol for executing individual file imports.

    This abstraction allows the service to work with any import executor,
    whether it's the actual use case or a test stub.
    """

    def __call__(
        self,
        service: str,
        request: PlayImportRequest,
        *,
        progress_emitter: ProgressEmitter | None = ...,
    ) -> OperationResult:
        """Execute a single file import.

        Args:
            service: The service that the file is from.
            request: What to import.
            progress_emitter: Progress reporting callback.

        Returns:
            Operation result from import
        """
        ...


@define(frozen=True, slots=True)
class BatchImportResult:
    """Result from batch file import operation.

    Attributes:
        total_files: Total number of files found
        successful: Number of successfully imported files
        failed: Number of failed imports
        failed_files: Why a file failed, by file name. These files stay
        incomplete_files: What a file lost for good, by file name. These are archived
        archived_files: List of successfully archived file paths
    """

    total_files: int
    successful: int
    failed: int
    failed_files: Mapping[str, str] = field(factory=dict[str, str])
    incomplete_files: Mapping[str, str] = field(factory=dict[str, str])
    archived_files: list[Path] = field(factory=list)


class BatchFileImportService:
    """Orchestrates batch import of multiple files with archiving.

    This service handles the application-level concerns of:
    - File discovery and validation
    - Sequential import execution
    - File archiving after successful import
    - Error handling and aggregation
    - Progress coordination

    It delegates the actual import work to the import use case via the
    executor protocol, maintaining clean separation of concerns.
    """

    _import_executor: ImportExecutorProtocol

    def __init__(self, import_executor: ImportExecutorProtocol) -> None:
        """Initialize service with import executor.

        Args:
            import_executor: Callable that executes individual file imports
        """
        self._import_executor = import_executor

    def discover_files(self, imports_dir: Path, pattern: str) -> list[Path]:
        """Discover files matching pattern in imports directory.

        Args:
            imports_dir: Directory to search for files
            pattern: Glob pattern (e.g., "Streaming_History_Audio_*.json")

        Returns:
            Sorted list of matching file paths
        """
        imports_dir.mkdir(parents=True, exist_ok=True)
        return sorted(imports_dir.glob(pattern))

    def import_files_batch(
        self,
        service: str,
        imports_dir: Path,
        imported_dir: Path,
        pattern: str,
        progress_emitter: ProgressEmitter,
    ) -> BatchImportResult:
        """Import all files matching pattern and archive on success.

        Args:
            service: The service that the files are from
            imports_dir: Directory containing files to import
            imported_dir: Directory to move successfully imported files
            pattern: Glob pattern for file discovery
            progress_emitter: Progress emitter for tracking

        Returns:
            Aggregated batch import result
        """
        # Ensure archive directory exists
        imported_dir.mkdir(parents=True, exist_ok=True)

        # Discover files
        pending_files = self.discover_files(imports_dir, pattern)

        if not pending_files:
            logger.info(f"No files found matching pattern: {pattern}")
            return BatchImportResult(total_files=0, successful=0, failed=0)

        logger.info(f"Found {len(pending_files)} files to import")

        # Process each file
        failed_files: dict[str, str] = {}
        incomplete_files: dict[str, str] = {}
        archived_files: list[Path] = []

        for file_path in pending_files:
            try:
                destination, lost = self._import_and_archive_file(
                    service=service,
                    file_path=file_path,
                    imported_dir=imported_dir,
                    progress_emitter=progress_emitter,
                )
                archived_files.append(destination)
                if lost is not None:
                    incomplete_files[file_path.name] = lost

            except Exception as e:
                logger.error(f"Failed to import {file_path.name}: {e}")
                failed_files[file_path.name] = str(e) or type(e).__name__
                # Continue with next file instead of failing entire batch

        return BatchImportResult(
            total_files=len(pending_files),
            successful=len(archived_files),
            failed=len(failed_files),
            failed_files=failed_files,
            incomplete_files=incomplete_files,
            archived_files=archived_files,
        )

    def _import_and_archive_file(
        self,
        *,
        service: str,
        file_path: Path,
        imported_dir: Path,
        progress_emitter: ProgressEmitter,
    ) -> tuple[Path, str | None]:
        """Import a single file, then archive it. Gives the new path, and what was lost.

        A file is archived when another import of it could bring nothing more. So one
        that could not be read stays, and one whose songs the service gave no answer
        about. A song that can't be written, or that nobody knows, doesn't hold its
        file: it would fail at every import. The plays of such a song are stored, as
        unresolved.

        Raises:
            RuntimeError: If the file has to stay. It says why.
        """
        logger.info(f"Importing file: {file_path.name}")
        request = PlayImportRequest(mode="file", file=file_path)

        result = self._import_executor(
            service, request, progress_emitter=progress_emitter
        )
        if result.summary_metrics.get("write_failed") > 0:
            # Another import can have written the same song first. The second try finds
            # it, and what the first one stored costs no request.
            result = self._import_executor(
                service, request, progress_emitter=progress_emitter
            )
        reason = result.failure_message or "the import failed"
        was_read = not result.is_failure or result.summary_metrics.get("raw_plays") > 0
        if not was_read or result.summary_metrics.get("unanswered") > 0:
            raise RuntimeError(reason)

        # Archive file after successful import
        destination = imported_dir / file_path.name
        _ = file_path.rename(destination)

        logger.info(f"Successfully imported and archived: {file_path.name}")
        return destination, reason if result.is_failure else None
