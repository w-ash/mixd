"""Alembic, configured to migrate the database that the environment names."""

from pathlib import Path

from alembic.config import Config

_SCRIPTS = Path(__file__).resolve().parents[2] / "alembic"


def alembic_config() -> Config:
    """Build the config without ``alembic.ini``.

    Its logging section would disable the loggers of the whole test process.
    """
    config = Config()
    config.set_main_option("script_location", str(_SCRIPTS))
    config.set_main_option("path_separator", "os")
    return config
