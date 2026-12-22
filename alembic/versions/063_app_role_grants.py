"""Grant the app's table access to the ``mixd_readwrite`` group role.

Row-level security applies only to a role that has no ``BYPASSRLS``, so the app
connects as its own login role and migrations keep the owner role. This
migration creates the ``NOLOGIN`` group that holds the app's privileges. The
login role is created outside the repository, because it has a password, and
gets the privileges through membership (``docs/deployment.md``). The upgrade
therefore succeeds whether or not a login role exists, and changes nothing for
an app that connects as the owner.

- Creating the group needs ``CREATEROLE``. If the migrating role does not have
  it, an administrator can create ``mixd_readwrite`` first.
- Default privileges cover only tables that the role running this migration
  creates later, so all migrations must run as the same role.
- ``alembic_version`` stays read-only for the group: only a migration writes it.
- The schema has no sequences: every primary key is a UUID made in Python.
- The downgrade keeps the group. Roles belong to the whole cluster, and a login
  role can still be a member.

Revision ID: 063_app_role_grants
Revises: 062_mb_url_rel_match_method
Create Date: 2026-12-21
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "063_app_role_grants"
down_revision: str | None = "062_mb_url_rel_match_method"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE_PRIVILEGES = "SELECT, INSERT, UPDATE, DELETE"


def upgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF NOT EXISTS (
                SELECT FROM pg_roles WHERE rolname = 'mixd_readwrite'
            ) THEN
                CREATE ROLE mixd_readwrite NOLOGIN;
            END IF;
        END $$
    """)
    op.execute("GRANT USAGE ON SCHEMA public TO mixd_readwrite")
    op.execute(
        f"GRANT {_TABLE_PRIVILEGES} ON ALL TABLES IN SCHEMA public TO mixd_readwrite"
    )
    op.execute("REVOKE INSERT, UPDATE, DELETE ON alembic_version FROM mixd_readwrite")
    op.execute(
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"GRANT {_TABLE_PRIVILEGES} ON TABLES TO mixd_readwrite"
    )


def downgrade() -> None:
    op.execute(
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"REVOKE {_TABLE_PRIVILEGES} ON TABLES FROM mixd_readwrite"
    )
    op.execute(
        f"REVOKE {_TABLE_PRIVILEGES} ON ALL TABLES IN SCHEMA public FROM mixd_readwrite"
    )
    op.execute("REVOKE USAGE ON SCHEMA public FROM mixd_readwrite")
