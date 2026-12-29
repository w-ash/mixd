"""Rate a song as the user does it, on every path that rates by hand."""

from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.use_cases.set_track_preferences import (
    PreferenceChange,
    SetTrackPreferencesCommand,
    SetTrackPreferencesUseCase,
)
from src.domain.entities.preference import PreferenceState
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures.tenants import TEST_USER_ID


async def rate_by_hand(
    session: AsyncSession,
    title: str,
    state: PreferenceState | None,
    *,
    at: datetime | None = None,
) -> None:
    """Set the rating of the song with this title, or clear it."""
    song = await session.scalar(
        text("SELECT id FROM tracks WHERE title = :title"), {"title": title}
    )
    await SetTrackPreferencesUseCase().execute(
        SetTrackPreferencesCommand(
            user_id=TEST_USER_ID,
            changes=[PreferenceChange(song, state)],
            source="manual",
            preferred_at=at or datetime.now(UTC),
        ),
        get_unit_of_work(session),
    )
