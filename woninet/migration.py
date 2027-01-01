from logging import getLogger
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import (
    DateTime,
    Float,
    Inspector,
    Integer,
    String,
    create_engine,
    inspect,
    text,
)
from sqlalchemy.engine.interfaces import ReflectedColumn

from woninet.settings import get_settings
from woninet.utilities.load_configuration import load_config_json

MIGRATIONS_DIR = Path(__file__).parent / "migrations" / "alembic"
BASELINE_REVISION = "2074851715ab"
core_logger = getLogger("core")


def _get_database_url(config_path: str) -> str:
    """
    Return the database URL or path based on the database engine
    (Path for SQLite, and connection URL for PostgreSQL).

    Args:
        config_path (str): Path to the config file to load.

    Raises:
        TypeError: If the database engine is missing or invalid.
        ValueError: If the database path is missing or unsupported.
    """
    config = load_config_json(config_path)
    database_config = config.get("database")

    if not isinstance(database_config, dict):
        raise TypeError("Invalid database configuration.")

    database_type = database_config.get("type")

    if not isinstance(database_type, str):
        raise TypeError("Database type is missing.")

    database_path = database_config.get("path")

    if database_type.lower() == "sqlite":
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("SQLite database path is missing.")

        path = Path(database_path)

        return f"sqlite:///{path.resolve()}"

    if database_type.lower() == "postgresql":
        database_url = get_settings().woninet_database_url or database_path

        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("PostgreSQL database URL is missing.")

        return database_url

    raise ValueError(f"Unsupported database type: {database_type}")


def _get_primary_key_positions(
    inspector: Inspector,
    table: str,
) -> dict[str, int]:
    """
    Map each primary-key column to its one-based constraint position.

    Args:
        inspector: SQLAlchemy inspector used to reflect the table constraint.
        table: Name of the table whose primary-key constraint is inspected.

    Returns:
        A mapping from primary-key column names to their positions in the
        constraint, starting at 1.
    """
    constraint = inspector.get_pk_constraint(table)

    return {
        column: position
        for position, column in enumerate(
            constraint.get("constrained_columns") or [],
            start=1,
        )
    }


def _log_schema_mismatch(what: str, expected: object, found: object) -> None:
    """
    Explain at debug level why a database is not a Woninet v2.3.0 database.

    Args:
        what (str): The difference, naming the table and column or index.
        expected (object): What a v2.3.0 database has.
        found (object): What the database has.
    """
    core_logger.debug(
        f"Not a Woninet v2.3.0 schema, {what}. Expected: {expected}. Found: {found}."
    )


def _type_name(type_: object) -> str:
    """Name the type affinity of a reflected or expected column type."""
    affinity = getattr(type_, "_type_affinity", type_)
    return getattr(affinity, "__name__", str(affinity))


def is_woninet_v2_3_0_valid(inspector: Inspector) -> bool:
    """
    Check whether the existing database schema matches the Woninet database
    from v2.3.0.
    """
    tables = [
        table for table in inspector.get_table_names() if table != "alembic_version"
    ]
    valid_tables = ["alert_event", "alert_state", "availability", "devices", "metrics"]

    if sorted(tables) != sorted(valid_tables):
        _log_schema_mismatch("the tables differ", sorted(valid_tables), sorted(tables))
        return False

    valid_columns: dict[str, dict[str, tuple[type, bool, int]]] = {
        "alert_event": {
            "id": (Integer(), False, 1),
            "device_ip": (String(), False, 0),
            "metric": (String(), False, 0),
            "value": (Float(), False, 0),
            "event_type": (String(), False, 0),
            "timestamp": (DateTime(), False, 0),
        },
        "alert_state": {
            "id": (Integer(), False, 1),
            "device_ip": (String(), False, 0),
            "metric": (String(), False, 0),
            "state": (String(), False, 0),
            "consecutive_checks": (Integer(), False, 0),
            "triggered_at": (DateTime(), False, 0),
        },
        "availability": {
            "device_ip": (String(), False, 1),
            "hour_start": (DateTime(), False, 2),
            "checks": (Integer(), False, 0),
            "up_checks": (Integer(), False, 0),
        },
        "devices": {
            "id": (Integer(), False, 1),
            "ip": (String(), False, 0),
            "mac": (String(), True, 0),
            "latency": (Float(), True, 0),
            "packet_loss": (Integer(), True, 0),
            "jitter": (Float(), True, 0),
            "last_seen": (DateTime(), False, 0),
        },
        "metrics": {
            "id": (Integer(), False, 1),
            "device_ip": (String(), False, 0),
            "metric": (String(), False, 0),
            "value": (Float(), True, 0),
            "timestamp": (DateTime(), False, 0),
        },
    }

    for table, expected_columns in valid_columns.items():
        columns: list[ReflectedColumn] = inspector.get_columns(table)
        actual_columns = {column["name"]: column for column in columns}

        if actual_columns.keys() != expected_columns.keys():
            _log_schema_mismatch(
                f"the columns of table {table!r} differ",
                sorted(expected_columns),
                sorted(actual_columns),
            )
            return False

        for name, (expected_type, nullable, primary_key) in expected_columns.items():
            column = actual_columns[name]
            if (
                column["type"]._type_affinity is not expected_type._type_affinity
                or column["nullable"] is not nullable
            ):
                _log_schema_mismatch(
                    f"column {table}.{name} differs",
                    f"{_type_name(expected_type)}, nullable={nullable}",
                    f"{_type_name(column['type'])}, nullable={column['nullable']}",
                )
                return False

            actual_primary_keys = _get_primary_key_positions(inspector, table)
            if actual_primary_keys.get(name, 0) != primary_key:
                _log_schema_mismatch(
                    f"the primary key position of column {table}.{name} differs",
                    primary_key,
                    actual_primary_keys.get(name, 0),
                )
                return False

    valid_indexes: dict[str, dict[str, tuple[tuple[str, ...], bool]]] = {
        "alert_event": {
            "ix_alert_event_device_ip": (("device_ip",), False),
            "ix_alert_event_event_type": (("event_type",), False),
            "ix_alert_event_metric": (("metric",), False),
            "ix_alert_event_timestamp": (("timestamp",), False),
        },
        "alert_state": {
            "ix_alert_state_consecutive_checks": (("consecutive_checks",), False),
            "ix_alert_state_device_ip": (("device_ip",), False),
            "ix_alert_state_metric": (("metric",), False),
            "ix_alert_state_state": (("state",), False),
            "ix_alert_state_triggered_at": (("triggered_at",), False),
        },
        "availability": {},
        "devices": {
            "ix_devices_ip": (("ip",), True),
            "ix_devices_last_seen": (("last_seen",), False),
            "ix_devices_mac": (("mac",), True),
        },
        "metrics": {
            "ix_metrics_device_ip": (("device_ip",), False),
            "ix_metrics_metric": (("metric",), False),
            "ix_metrics_timestamp": (("timestamp",), False),
        },
    }

    for table, expected_indexes in valid_indexes.items():
        indexes = inspector.get_indexes(table)
        actual_indexes = {
            index["name"]: (tuple(index["column_names"]), bool(index["unique"]))
            for index in indexes
            # PostgreSQL also reports the indexes that back UNIQUE constraints.
            # Those are validated separately via get_unique_constraints().
            if not index.get("duplicates_constraint")
        }

        if actual_indexes != expected_indexes:
            _log_schema_mismatch(
                f"the indexes of table {table!r} differ",
                expected_indexes,
                actual_indexes,
            )
            return False

    valid_unique_constraints = {
        "alert_state": {
            "uix_device_metric": ("device_ip", "metric"),
        },
    }

    for table, expected_constraints in valid_unique_constraints.items():
        constraints = inspector.get_unique_constraints(table)

        actual_constraints = {
            constraint["name"]: tuple(constraint["column_names"])
            for constraint in constraints
        }

        if actual_constraints != expected_constraints:
            _log_schema_mismatch(
                f"the unique constraints of table {table!r} differ",
                expected_constraints,
                actual_constraints,
            )
            return False

    return True


def build_alembic_config(database_url: str) -> Config:
    """
    Build the Alembic configuration in code, so no alembic.ini file is needed.
    Shared by the application and by the contributor tooling.
    """
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return config


def run_migrations(config_path: str) -> None:
    """
    Stamp and/or migrate the database when necessary.

    `run_migrations()` stamps databases validated against the
    Woninet v2.3.0 schema with the baseline revision, then
    migrates them to the latest revision.
    On fresh starts, when no database exists, it creates the
    database and applies all migrations.

    Args:
        config_path (str): Path to the config file to load.

    Raises:
        RuntimeError: If the existing database schema does not
            match the Woninet v2.3.0 schema, or if the existing
            database contains an unknown or multiple Alembic
            revisions.
    """
    database_url = _get_database_url(config_path)
    config = build_alembic_config(database_url)

    script = ScriptDirectory.from_config(config)
    engine = create_engine(database_url)

    try:
        action = None

        with engine.connect() as connection:
            inspector = inspect(connection)
            tables = inspector.get_table_names()

            if not tables:
                action = "upgrade"

            elif "alembic_version" in tables:
                revisions = (
                    connection.execute(text("SELECT version_num FROM alembic_version"))
                    .scalars()
                    .all()
                )

                if len(revisions) != 1:
                    raise RuntimeError(
                        f"Expected one Alembic revision, found {len(revisions)}."
                    )

                current_revision = revisions[0]

                try:
                    revision = script.get_revision(current_revision)
                except CommandError as e:
                    raise RuntimeError(
                        f"Unknown Alembic revision: {current_revision}"
                    ) from e

                if revision is None:
                    raise RuntimeError(f"Unknown Alembic revision: {current_revision}")

                action = "upgrade"

            elif is_woninet_v2_3_0_valid(inspector):
                action = "stamp"

            else:
                raise RuntimeError(
                    "Unrecognized database schema. Migration aborted. "
                    "Run with -v to see which part of the schema differs."
                )

        # Inspection connection is now closed.
        if action == "stamp":
            command.stamp(config, BASELINE_REVISION)

        if action in ("stamp", "upgrade"):
            command.upgrade(config, "head")

    finally:
        engine.dispose()
