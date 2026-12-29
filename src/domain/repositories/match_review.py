"""Match-review repository protocol.

Split from the former monolithic ``interfaces.py``.
"""

from collections.abc import Awaitable, Sequence
from typing import Protocol
from uuid import UUID

from src.domain.entities.match_review import MatchReview


class MatchReviewRepositoryProtocol(Protocol):
    """Repository interface for match review queue operations."""

    def list_pending_reviews(
        self,
        *,
        user_id: str,
        limit: int = 50,
        offset: int = 0,
        sort_by: str = "confidence_desc",
    ) -> Awaitable[tuple[list[MatchReview], int]]:
        """List pending reviews with pagination and sorting."""
        ...

    def get_review_by_id(
        self, review_id: UUID, *, user_id: str
    ) -> Awaitable[MatchReview | None]:
        """Get a single review by ID, verifying ownership."""
        ...

    def create_reviews_batch(
        self, reviews: list[MatchReview]
    ) -> Awaitable[list[MatchReview]]:
        """Create or refresh review entries, returning only the rows written.

        A review the user has already accepted or rejected is left alone and
        omitted from the result — the caller needs to know which questions it
        actually asked, not which ones it offered.
        """
        ...

    def existing_review_keys(
        self, keys: Sequence[tuple[UUID, UUID]]
    ) -> Awaitable[frozenset[tuple[UUID, UUID]]]:
        """Which (track_id, connector_track_id) pairs already have a review row, any status."""
        ...

    def update_review_status(
        self, review_id: UUID, status: str
    ) -> Awaitable[MatchReview]:
        """Update a review's status (accept/reject)."""
        ...

    def accept_pending(
        self, track_id: UUID, connector_track_id: UUID, *, user_id: str
    ) -> Awaitable[None]:
        """Accept the open review of a pair, if there is one."""
        ...

    def count_pending(self, *, user_id: str) -> Awaitable[int]:
        """Count pending reviews."""
        ...

    def count_stale_pending(
        self, older_than_days: int, *, user_id: str
    ) -> Awaitable[int]:
        """Count pending reviews older than the given threshold."""
        ...

    def count_created_since(self, days: int, *, user_id: str) -> Awaitable[int]:
        """Count reviews (any status) created within the last N days.

        Review-inflow signal — how fast new reviews are entering the queue,
        independent of whether they've since been resolved.
        """
        ...

    def count_pending_by_method(self, *, user_id: str) -> Awaitable[dict[str, int]]:
        """Count pending reviews grouped by match_method.

        Used to isolate e.g. the ``isrc_suspect`` pending depth from the
        overall queue.
        """
        ...
