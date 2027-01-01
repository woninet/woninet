from alembic import command
from alembic.util import CommandError

from woninet.migration import build_alembic_config


def test_models_match_the_migrations(tmp_path):
    """A model change without a migration must fail here."""
    config = build_alembic_config(f"sqlite:///{tmp_path / 'check.db'}")
    command.upgrade(config, "head")

    try:
        command.check(config)
    except CommandError as e:
        raise AssertionError(
            "The models differ from the migrations. "
            'Run: python scripts/new_migration.py "description"'
        ) from e
