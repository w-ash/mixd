"""Migration 067's inlined vocabularies must equal the domain's.

The migration inlines its value lists so it stays a frozen record of the schema
at that revision. A vocabulary member added in the domain without a follow-up
migration fails here, and so does a constraint whose rendered text differs
between the ORM and the migration.
"""

import importlib.util
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import CheckConstraint

from src.infrastructure.persistence.database.models import (
    DatabaseModel,
    DBAlbum,
    DBAlbumArtist,
    DBAlbumMapping,
)

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[3] / "alembic" / "versions" / "067_album_tables.py"
)


def _load_migration() -> Any:
    spec = importlib.util.spec_from_file_location("migration_067", _MIGRATION_PATH)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


migration = _load_migration()


@pytest.mark.parametrize(
    ("model", "column", "vocabulary"),
    [
        (DBAlbum, "album_type", migration.ALBUM_TYPES),
        (DBAlbumMapping, "match_method", migration.MATCH_METHODS),
        (DBAlbumMapping, "origin", migration.MAPPING_ORIGINS),
    ],
)
def test_the_orm_check_has_the_migrations_text(
    model: type[DatabaseModel], column: str, vocabulary: tuple[str, ...]
) -> None:
    table = model.__table__
    name = f"ck_{table.name}_{column}_vocabulary"
    (check,) = (
        c
        for c in table.constraints
        if isinstance(c, CheckConstraint) and c.name == name
    )

    assert str(check.sqltext) == migration._in_list(column, vocabulary)


@pytest.mark.parametrize("model", [DBAlbum, DBAlbumMapping, DBAlbumArtist])
def test_every_user_scoped_table_is_under_rls_with_no_default_tenant(
    model: type[DatabaseModel],
) -> None:
    column = model.__table__.c.user_id

    assert model.__table__.name in migration._RLS_TABLES
    assert not column.nullable
    assert column.server_default is None
    assert column.default is None
