"""mixd decides how often it looks for new Apple plays.

A schedule of Apple's plays was daily or weekly. It gets the interval that polling
starts from, and the poller changes it from there. One that is off stays off.

The release before this one runs a schedule with an interval too, so it can still run
while this does. A user who saves the schedule there in that minute gives it back its
old cadence; its first poll puts it on an interval again.

Revision ID: 076_apple_plays_polled
Revises: 074_sync_target_names
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "076_apple_plays_polled"
down_revision: str | None = "074_sync_target_names"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Every tenant's rows. ``row_security = off`` makes a policy an error where it
    # would hide rows.
    op.execute(sa.text("SET LOCAL row_security = off"))
    op.execute(
        sa.text(
            "UPDATE schedules SET day_of_week = NULL, interval_minutes = 30,"
            # A weekly one could be due in six days.
            " next_run_at = LEAST(next_run_at, now() + interval '30 minutes')"
            " WHERE sync_target = 'apple:plays' AND interval_minutes IS NULL"
        )
    )


def downgrade() -> None:
    """Make each one daily at its stored hour. The weekday is lost."""
    op.execute(sa.text("SET LOCAL row_security = off"))
    op.execute(
        sa.text(
            "UPDATE schedules SET interval_minutes = NULL"
            " WHERE sync_target = 'apple:plays'"
        )
    )
