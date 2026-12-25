"""Give a name key to the artists that were stored without one.

The release before migration 071 does not know ``artists.name_key``. It still ran
while 071 was deployed, so an artist that it stored then has no key, and is
nobody's namesake.

The column still accepts NULL. When 071 and this migration are deployed
together, that same release runs beside both, and a required column would refuse
its imports.

Revision ID: 072_fill_name_keys
Revises: 071_artist_groups
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from src.domain.matching.text_normalization import comparison_key

# revision identifiers, used by Alembic.
revision: str = "072_fill_name_keys"
down_revision: str | None = "071_artist_groups"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Every tenant's artists. ``row_security = off`` makes a policy an error
    # where it would hide rows.
    op.execute(sa.text("SET LOCAL row_security = off"))
    connection = op.get_bind()
    unkeyed = connection.execute(
        sa.text("SELECT id, name FROM artists WHERE name_key IS NULL")
    ).all()
    connection.execute(
        sa.text(
            "UPDATE artists SET name_key = named.key"
            " FROM unnest(CAST(:ids AS uuid[]), CAST(:keys AS text[]))"
            " AS named(id, key) WHERE artists.id = named.id"
        ),
        {
            "ids": [row.id for row in unkeyed],
            "keys": [comparison_key(row.name) for row in unkeyed],
        },
    )


def downgrade() -> None:
    """Nothing to restore: the release before this one reads the keys too."""
