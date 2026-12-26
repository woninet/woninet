"""
Create a new Alembic revision from the changes made to the SQLAlchemy models.

Usage:
    python scripts/new_migration.py "add column to devices"

The script migrates a throwaway SQLite database to the latest revision and
autogenerates the new revision against it, so no alembic.ini file, config.json
or existing database is required.
"""

import argparse
import sys
import tempfile
from pathlib import Path

from alembic import command
from alembic.util import CommandError

from woninet.migration import build_alembic_config


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("message", help="Short description of the schema change.")
    message = parser.parse_args().message

    with tempfile.TemporaryDirectory() as directory:
        url = f"sqlite:///{Path(directory) / 'autogenerate.db'}"
        config = build_alembic_config(url)

        command.upgrade(config, "head")

        try:
            command.check(config)
        except CommandError:
            pass  # Schema changes were detected: generate the revision below.
        else:
            print("No schema changes detected. No revision created.", file=sys.stderr)
            return 1

        script = command.revision(config, message=message, autogenerate=True)

    print(f"Created {script.path}\nReview it before committing.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
