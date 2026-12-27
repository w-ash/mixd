"""A cached playlist says its cover, its number of songs and who may add to it.

The first two were read out of Spotify's payload. Each service's adapter fills them
now, and both can be empty. The payload keeps its keys, so a downgrade loses nothing.
``can_add`` is true until a service says that the user can't add songs.

What a user's listing records of a playlist gets the size after mixd's last write and
its time. Both are empty until mixd writes to one.

The release before this one doesn't know the columns. A row that it writes while this
runs gets the first two at the user's next listing, and the default of the third.

Revision ID: 077_playlist_cover_and_count
Revises: 076_apple_plays_polled
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "077_playlist_cover_and_count"
down_revision: str | None = "076_apple_plays_polled"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("connector_playlists", sa.Column("cover_url", sa.String()))
    op.add_column("connector_playlists", sa.Column("track_count", sa.Integer()))
    op.add_column(
        "connector_playlists",
        sa.Column("can_add", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    op.add_column("user_connector_playlists", sa.Column("written_count", sa.Integer()))
    op.add_column(
        "user_connector_playlists",
        sa.Column("written_at", sa.DateTime(timezone=True)),
    )
    # A playlist without a total and without stored songs was never counted.
    op.execute(
        sa.text(
            "UPDATE connector_playlists SET"
            " cover_url = NULLIF(raw_metadata->'images'->0->>'url', ''),"
            " track_count = CASE jsonb_typeof(raw_metadata->'total_tracks')"
            " WHEN 'number' THEN (raw_metadata->>'total_tracks')::int"
            " ELSE NULLIF(jsonb_array_length(items), 0) END"
        )
    )


def downgrade() -> None:
    op.drop_column("user_connector_playlists", "written_at")
    op.drop_column("user_connector_playlists", "written_count")
    op.drop_column("connector_playlists", "can_add")
    op.drop_column("connector_playlists", "track_count")
    op.drop_column("connector_playlists", "cover_url")
