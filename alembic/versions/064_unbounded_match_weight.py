"""Let ``match_reviews.match_weight`` hold the value that the matcher computes.

Migration 004 limited the column to 0.0-1.0. The matcher stores a sum of
log-likelihood ratios there, which has no bounds: an exact artist alone adds
6.2. The database refused those rows, and the repository drops a refused row, so
most match reviews never reached the user's queue.

The downgrade adds the old check as ``NOT VALID``, because the rows stored since
do not satisfy it.

Revision ID: 064_unbounded_match_weight
Revises: 063_app_role_grants
Create Date: 2026-12-22
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "064_unbounded_match_weight"
down_revision: str | None = "063_app_role_grants"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CHECK = "ck_match_reviews_chk_review_match_weight_range"


def upgrade() -> None:
    op.drop_constraint(op.f(_CHECK), "match_reviews", type_="check")


def downgrade() -> None:
    op.create_check_constraint(
        op.f(_CHECK),
        "match_reviews",
        "match_weight >= 0.0 AND match_weight <= 1.0",
        postgresql_not_valid=True,
    )
