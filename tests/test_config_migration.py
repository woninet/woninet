"""
Tests for upgrading a configuration file that still has `target_ip_list`.

Every existing installation has this file, so a mistake here silently stops
monitoring after the update.
"""

import json
import logging

import pytest

from woninet import main
from woninet.utilities import config_file
from woninet.utilities.config_file import convert_legacy_targets
from woninet.utilities.create_configuration import create_config_json
from woninet.utilities.load_configuration import load_config_json
from woninet.utilities.update_configuration import update_config_json

NAMED_DEFAULT = {"name": "default", "targets": ["192.0.2.99"]}
OFFICE = {"name": "office", "targets": ["192.0.2.10-12"], "source": "127.0.0.1"}


@pytest.fixture(autouse=True)
def fresh_monitor(monkeypatch):
    """`create_monitor` keeps one instance in a global, so start each test without."""
    monkeypatch.setattr(main, "monitor", None)
    monkeypatch.setattr(main, "diagnostics", main.DiagnosticManager())


@pytest.fixture
def config_path(tmp_path):
    """A configuration file in the format of the previous version."""
    path = tmp_path / "config.json"
    create_config_json(str(path))
    config = json.loads(path.read_text())
    del config["networks"]
    config["target_ip_list"] = ["192.0.2.1", "192.0.2.20-22"]
    path.write_text(json.dumps(config, indent=4))
    return path


def edit_config(path, **changes):
    config = json.loads(path.read_text())
    config.update(changes)
    path.write_text(json.dumps(config, indent=4))


# --- The conversion ----------------------------------------------------------


def test_the_list_becomes_a_default_network_that_is_scanned_as_before(config_path):
    original = json.loads(config_path.read_text())
    config = load_config_json(str(config_path))

    assert "target_ip_list" not in config
    assert config["networks"] == [
        {"name": "default", "targets": ["192.0.2.1", "192.0.2.20-22"]}
    ]
    assert json.loads(config_path.read_text()) == config
    for key in ("monitoring", "database", "alert_rules"):
        assert config[key] == original[key]


def test_the_original_file_is_kept_as_a_backup(config_path):
    original = config_path.read_text()
    load_config_json(str(config_path))
    assert (config_path.parent / "config.json.bak").read_text() == original


def test_an_older_backup_is_never_overwritten(config_path):
    first = config_path.parent / "config.json.bak"
    first.write_text("precious")
    original = config_path.read_text()
    load_config_json(str(config_path))
    assert first.read_text() == "precious"
    assert (config_path.parent / "config.json.bak1").read_text() == original


def test_loading_again_changes_nothing(config_path):
    load_config_json(str(config_path))
    converted = config_path.read_text()
    load_config_json(str(config_path))
    assert config_path.read_text() == converted
    assert [p.name for p in config_path.parent.glob("*.bak*")] == ["config.json.bak"]


def test_the_old_comma_separated_string_is_converted(config_path):
    edit_config(config_path, target_ip_list="192.0.2.1, 192.0.2.5-6")
    config = load_config_json(str(config_path))
    assert config["networks"] == [
        {"name": "default", "targets": ["192.0.2.1", "192.0.2.5-6"]}
    ]


@pytest.mark.parametrize("empty", [[], "", None])
def test_an_empty_list_becomes_an_empty_default_network(config_path, empty):
    edit_config(config_path, target_ip_list=empty)
    config = load_config_json(str(config_path))
    assert config["networks"] == [{"name": "default", "targets": []}]


def test_the_default_network_is_added_in_front_of_other_networks(config_path):
    edit_config(config_path, networks=[OFFICE])
    config = load_config_json(str(config_path))
    assert [n["name"] for n in config["networks"]] == ["default", "office"]
    assert config["networks"][1] == OFFICE


def test_an_empty_list_does_not_add_a_network_next_to_existing_ones():
    config = {"target_ip_list": [], "networks": [OFFICE]}
    assert convert_legacy_targets(config)
    assert config == {"networks": [OFFICE]}


def test_a_configuration_without_the_old_setting_is_not_touched(tmp_path):
    path = tmp_path / "config.json"
    create_config_json(str(path))
    before = path.read_text()
    assert load_config_json(str(path))["networks"] == [
        {"name": "default", "targets": []}
    ]
    assert path.read_text() == before
    assert not list(tmp_path.glob("*.bak*"))


def test_a_conflicting_default_network_stops_the_upgrade(config_path):
    edit_config(config_path, networks=[NAMED_DEFAULT])
    before = config_path.read_text()
    with pytest.raises(ValueError, match="both in the configuration"):
        load_config_json(str(config_path))
    assert config_path.read_text() == before
    assert not list(config_path.parent.glob("*.bak*"))


def test_an_old_setting_of_the_wrong_type_is_reported(config_path):
    edit_config(config_path, target_ip_list={"a": 1})
    before = config_path.read_text()
    with pytest.raises(TypeError):
        load_config_json(str(config_path))
    assert config_path.read_text() == before


# --- Files that cannot be written --------------------------------------------


def test_a_file_that_cannot_be_written_is_converted_in_memory(
    config_path, monkeypatch, caplog
):
    def refuse(*args, **kwargs):
        raise PermissionError("read-only file system")

    monkeypatch.setattr(config_file, "write_config_json", refuse)
    before = config_path.read_text()

    with caplog.at_level(logging.INFO, logger="core"):
        config = load_config_json(str(config_path))

    assert config["networks"] == [
        {"name": "default", "targets": ["192.0.2.1", "192.0.2.20-22"]}
    ]
    assert config_path.read_text() == before
    assert "could not be updated" in caplog.text


def test_a_failed_backup_does_not_replace_the_file(config_path, monkeypatch):
    def refuse(*args, **kwargs):
        raise PermissionError("no space")

    monkeypatch.setattr(config_file.shutil, "copy2", refuse)
    before = config_path.read_text()
    config = load_config_json(str(config_path))
    assert config["networks"][0]["name"] == "default"
    assert config_path.read_text() == before  # no backup, so no rewrite


# --- Other ways to reach an old file -----------------------------------------


def test_saving_settings_never_writes_both_settings(config_path):
    update_config_json(str(config_path), 8, None, None)
    saved = json.loads(config_path.read_text())
    assert "target_ip_list" not in saved
    assert saved["networks"] == [
        {"name": "default", "targets": ["192.0.2.1", "192.0.2.20-22"]}
    ]
    assert saved["monitoring"]["max_workers"] == 8


def test_the_monitor_reads_an_old_file_without_writing_it(config_path, monkeypatch):
    monkeypatch.chdir(config_path.parent)
    main.run_migrations(str(config_path))  # reads the file through the loader
    # Restore the old format: this checks `NetworkMonitorCore.load_config_json`.
    edit_config(config_path, target_ip_list=["192.0.2.7"], networks=[])
    config = json.loads(config_path.read_text())
    monitor = main.create_monitor(
        None,
        [],
        config["database"],
        0,
        0,
        0,
        config["monitoring"]["max_workers"],
        main.get_core_logger(),
        config["alert_rules"],
        str(config_path),
        main.diagnostics,
    )
    before = config_path.read_text()
    networks = monitor.load_config_json()["networks"]
    assert networks == [{"name": "default", "targets": ["192.0.2.7"]}]
    assert config_path.read_text() == before


def test_an_upgraded_installation_scans_the_same_addresses(config_path, monkeypatch):
    """End to end: old file in, same candidate devices out."""
    monkeypatch.chdir(config_path.parent)
    config = load_config_json(str(config_path))
    main.run_migrations(str(config_path))
    monitor = main.create_monitor(
        None,
        config["networks"],
        config["database"],
        0,
        0,
        0,
        config["monitoring"]["max_workers"],
        main.get_core_logger(),
        config["alert_rules"],
        str(config_path),
        main.diagnostics,
    )
    assert monitor.is_healthy()
    assert set(monitor.candidate_devices) == {
        "192.0.2.1",
        "192.0.2.20",
        "192.0.2.21",
        "192.0.2.22",
    }
