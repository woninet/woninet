"""
Tests for the command-line arguments that control logging, for logging.yaml as
adjusted by `-v`, and for the messages that explain a rejected database schema.
"""

import json
import logging
import logging.config
import sys
from argparse import Namespace

import pytest
from sqlalchemy import create_engine, inspect, text

from woninet import main, migration
from woninet.database.tables import Base
from woninet.utilities import logger as logger_module
from woninet.utilities.arguments import args
from woninet.utilities.create_configuration import create_config_json

LOGGERS = ("core", "uvicorn", "uvicorn.error", "uvicorn.access", "alembic", "")


@pytest.fixture(autouse=True)
def restore_logging():
    """`dictConfig` changes loggers for the whole process, so put them back."""
    saved = {
        name: (
            list(logging.getLogger(name).handlers),
            logging.getLogger(name).level,
            logging.getLogger(name).propagate,
        )
        for name in LOGGERS
    }
    yield
    for name, (handlers, level, propagate) in saved.items():
        log = logging.getLogger(name)
        for handler in list(log.handlers):
            if handler not in handlers:
                log.removeHandler(handler)
                handler.close()
        log.handlers[:] = handlers
        log.setLevel(level)
        log.propagate = propagate


def namespace(verbose=0, logs=None, color="true"):
    return Namespace(verbose=verbose, logs=logs, color=color)


def level_of(name):
    return logging.getLevelName(logging.getLogger(name).level)


# --- Arguments ---------------------------------------------------------------


def parse(monkeypatch, *flags):
    monkeypatch.setattr(sys, "argv", ["woninet", *flags])
    return args()


def test_the_cli_mode_no_longer_exists(monkeypatch, capsys):
    with pytest.raises(SystemExit) as error:
        parse(monkeypatch, "--cli")
    assert error.value.code == 2
    assert "--cli" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("flags", "verbose"),
    [((), 0), (("-v",), 1), (("--verbose",), 1), (("-vv",), 2)],
)
def test_verbose_flag(monkeypatch, flags, verbose):
    assert parse(monkeypatch, *flags).verbose == verbose


def test_the_trace_level_is_gone():
    assert not hasattr(logging.Logger, "trace")
    assert not hasattr(logger_module, "TRACE_LEVEL")
    assert logging.DEBUG in logger_module.ColorFormatter.COLORS
    assert 5 not in logger_module.ColorFormatter.COLORS


# --- logging.yaml ------------------------------------------------------------


def test_default_logging_has_one_level_for_server_and_core():
    config = main.load_logging_yaml(namespace())
    assert {config["loggers"][name]["level"] for name in config["loggers"]} == {"INFO"}
    assert config["handlers"]["console"]["level"] == "INFO"
    assert "file" not in config["handlers"]
    assert all("file" not in log["handlers"] for log in config["loggers"].values())


def test_logs_option_adds_the_file_handler_to_every_logger(tmp_path):
    path = str(tmp_path / "woninet.log")
    config = main.load_logging_yaml(namespace(logs=path))
    assert config["handlers"]["file"]["filename"] == path
    assert all("file" in log["handlers"] for log in config["loggers"].values())


@pytest.mark.parametrize("logs", [False, True])
def test_verbose_sets_debug_for_the_core_and_the_handlers(tmp_path, logs):
    path = str(tmp_path / "woninet.log") if logs else None
    config = main.load_logging_yaml(namespace(verbose=1, logs=path))
    assert config["loggers"]["core"]["level"] == "DEBUG"
    assert config["handlers"]["console"]["level"] == "DEBUG"
    assert ("file" in config["handlers"]) is logs
    if logs:
        assert config["handlers"]["file"]["level"] == "DEBUG"
    # The server and Alembic keep their own level.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "alembic"):
        assert config["loggers"][name]["level"] == "INFO"


def test_repeating_the_verbose_flag_changes_nothing():
    assert main.load_logging_yaml(namespace(verbose=2)) == main.load_logging_yaml(
        namespace(verbose=1)
    )


# --- The core logger ---------------------------------------------------------


@pytest.mark.parametrize(
    ("verbose", "level"), [(0, "INFO"), (1, "DEBUG"), (2, "DEBUG")]
)
def test_core_logger_level(verbose, level):
    logging.getLogger("core").handlers.clear()
    assert main.configure_logger(namespace(verbose=verbose)).level == getattr(
        logging, level
    )


@pytest.mark.parametrize("verbose", [0, 1])
def test_starting_the_server_does_not_change_the_core_level(verbose, tmp_path):
    """Uvicorn applies logging.yaml after the core logger was configured."""
    logging.getLogger("core").handlers.clear()
    arguments = namespace(verbose=verbose, logs=str(tmp_path / "woninet.log"))
    before = main.configure_logger(arguments).level
    logging.config.dictConfig(main.load_logging_yaml(arguments))
    assert logging.getLogger("core").level == before


@pytest.mark.parametrize("verbose", [0, 1])
def test_server_and_core_write_the_same_file_at_the_same_level(verbose, tmp_path):
    path = tmp_path / "woninet.log"
    logging.config.dictConfig(
        main.load_logging_yaml(namespace(verbose=verbose, logs=str(path)))
    )
    logging.getLogger("core").debug("core debug")
    logging.getLogger("core").info("core info")
    logging.getLogger("uvicorn.error").debug("server debug")
    logging.getLogger("uvicorn.error").info("server info")
    text_ = path.read_text()
    assert "core info" in text_ and "server info" in text_
    assert ("core debug" in text_) is bool(verbose)
    assert "server debug" not in text_


# --- Why a database is not recognized ----------------------------------------


@pytest.fixture
def schema_log(caplog):
    caplog.set_level(logging.DEBUG, logger="core")

    def check(engine):
        caplog.clear()
        assert migration.is_woninet_v2_3_0_valid(inspect(engine)) is False
        messages = [r.getMessage() for r in caplog.records if r.name == "core"]
        assert len(messages) == 1, messages
        return messages[0]

    return check


def test_an_unknown_set_of_tables_is_explained(schema_log):
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE other (id INTEGER)"))
    assert schema_log(engine) == (
        "Not a Woninet v2.3.0 schema, the tables differ. Expected: "
        "['alert_event', 'alert_state', 'availability', 'devices', 'metrics']. "
        "Found: ['other']."
    )


def test_a_missing_column_names_the_table_and_the_columns(schema_log):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE devices"))
        connection.execute(
            text(
                "CREATE TABLE devices (id INTEGER NOT NULL PRIMARY KEY, "
                "ip VARCHAR NOT NULL, mac VARCHAR, latency FLOAT, "
                "packet_loss INTEGER, last_seen DATETIME NOT NULL)"
            )
        )
    message = schema_log(engine)
    assert "the columns of table 'devices' differ" in message
    # "Expected" lists the v2.3.0 columns and "Found" the database's columns.
    expected, found = message.split("Expected: ")[1].split(". Found: ")
    assert "'jitter'" in expected
    assert "'jitter'" not in found


def test_a_different_column_type_names_the_column(schema_log):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE devices"))
        connection.execute(
            text(
                "CREATE TABLE devices (id INTEGER NOT NULL PRIMARY KEY, "
                "ip INTEGER NOT NULL, mac VARCHAR, latency FLOAT, "
                "packet_loss INTEGER, jitter FLOAT, last_seen DATETIME NOT NULL)"
            )
        )
    assert schema_log(engine) == (
        "Not a Woninet v2.3.0 schema, column devices.ip differs. "
        "Expected: String, nullable=False. Found: Integer, nullable=False."
    )


def test_a_different_index_shows_what_is_expected_and_what_was_found(schema_log):
    """The current schema has a non-unique MAC index, v2.3.0 had a unique one."""
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    message = schema_log(engine)
    assert "the indexes of table 'devices' differ" in message
    expected, found = message.split("Expected: ")[1].split(". Found: ")
    assert "'ix_devices_mac': (('mac',), True)" in expected
    assert "'ix_devices_mac': (('mac',), False)" in found


def test_an_unrecognized_schema_points_to_the_verbose_flag(tmp_path):
    database = tmp_path / "woninet.db"
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE other (id INTEGER)"))
    engine.dispose()
    config = tmp_path / "config.json"
    create_config_json(str(config))
    data = json.loads(config.read_text())
    data["database"] = {
        "type": "sqlite",
        "path": str(database),
        "metric_retention_days": 0,
        "availability_retention_days": 0,
    }
    config.write_text(json.dumps(data))
    try:
        migration.run_migrations(str(config))
    except RuntimeError as error:
        assert "Unrecognized database schema" in str(error)
        assert "-v" in str(error)
    else:  # pragma: no cover
        pytest.fail("the database was accepted")
