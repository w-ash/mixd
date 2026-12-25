"""Store Apple Music's sign-ins as ``apple``, the name that every other row uses.

The release before this one looks for ``apple_music``. While it still runs, it
shows Apple Music as not connected, and a sign-in that it stores then stays under
the old name: the user signs in again.

Revision ID: 073_one_name_for_apple
Revises: 072_fill_name_keys
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "073_one_name_for_apple"
down_revision: str | None = "072_fill_name_keys"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _rename(old: str, new: str) -> None:
    # Every tenant's sign-ins. ``row_security = off`` makes a policy an error
    # where it would hide rows.
    op.execute(sa.text("SET LOCAL row_security = off"))
    names = {"old": old, "new": new}
    # A user can have both when an earlier run was taken back. The newer one works.
    op.execute(
        sa.text(
            "DELETE FROM oauth_tokens AS stale USING oauth_tokens AS kept"
            " WHERE stale.user_id = kept.user_id"
            " AND stale.service IN (:old, :new) AND kept.service IN (:old, :new)"
            " AND (stale.updated_at, stale.id) < (kept.updated_at, kept.id)"
        ).bindparams(**names)
    )
    for table in ("oauth_tokens", "oauth_states"):
        op.execute(
            sa.text(
                f"UPDATE {table} SET service = :new WHERE service = :old"
            ).bindparams(**names)
        )


def upgrade() -> None:
    _rename("apple_music", "apple")


def downgrade() -> None:
    _rename("apple", "apple_music")
