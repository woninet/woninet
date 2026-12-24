"""Reading, writing and upgrading the JSON configuration file."""

import json
import os
import shutil
import tempfile
from logging import getLogger
from pathlib import Path

from woninet.utilities.validation import parse_targets

LEGACY_TARGETS_KEY = "target_ip_list"
DEFAULT_NETWORK_NAME = "default"
core_logger = getLogger("core")


def write_config_json(config_json_path: str, config: dict) -> None:
    """
    Atomically replace the configuration file.

    The data is written to a temporary file in the same directory first, so a
    crash cannot leave half a configuration. The file keeps its permissions.

    Args:
        config_json_path (str): Path of the configuration JSON file.
        config (dict): The complete configuration to write.
    """
    path = Path(config_json_path).resolve()
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w") as file:
            json.dump(config, file, indent=4)
            file.flush()
            os.fsync(file.fileno())
        shutil.copymode(path, temporary)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def convert_legacy_targets(config: dict) -> bool:
    """
    Move the old `target_ip_list` setting into the `networks` setting, in place.

    The addresses become a network named `default` with no source address and
    no interval, so they are scanned exactly as before. If `networks` already
    has entries, `default` is added in front of them.

    Args:
        config (dict): Parsed configuration data.

    Returns:
        bool: `True` if the configuration had `target_ip_list` and was changed.

    Raises:
        TypeError: If `target_ip_list` or `networks` has the wrong type.
        ValueError: If `target_ip_list` has addresses and `networks` already
            has a network named `default`. Merging them would be a guess.
    """
    if LEGACY_TARGETS_KEY not in config:
        return False

    legacy = config[LEGACY_TARGETS_KEY]
    targets = [] if legacy is None else parse_targets(legacy)

    networks = config.get("networks")
    if networks is None:
        networks = []
    if not isinstance(networks, list):
        raise TypeError("networks must be a list.")

    has_default = any(
        isinstance(network, dict) and network.get("name") == DEFAULT_NETWORK_NAME
        for network in networks
    )
    if has_default and targets:
        raise ValueError(
            f"`{LEGACY_TARGETS_KEY}` and a network named {DEFAULT_NETWORK_NAME!r} "
            f"are both in the configuration. Move the addresses into that network "
            f"and remove `{LEGACY_TARGETS_KEY}`."
        )
    if not has_default and (targets or not networks):
        networks.insert(0, {"name": DEFAULT_NETWORK_NAME, "targets": targets})

    config["networks"] = networks
    del config[LEGACY_TARGETS_KEY]
    return True


def _backup_path(path: Path) -> Path:
    """Return a backup file name that does not overwrite an earlier backup."""
    candidate = path.with_name(path.name + ".bak")
    number = 1
    while candidate.exists():
        candidate = path.with_name(f"{path.name}.bak{number}")
        number += 1
    return candidate


def migrate_legacy_config(config_json_path: str, config: dict) -> dict:
    """
    Upgrade a configuration file that still has `target_ip_list`.

    The original file is copied to `<name>.bak` before the converted
    configuration replaces it. If the files cannot be written (for example, a
    read-only Docker mount), the converted configuration is still returned and
    only used in memory, with a warning.

    Args:
        config_json_path (str): Path of the configuration JSON file.
        config (dict): Configuration just read from that file. It is changed in
            place.

    Returns:
        dict: The configuration, without `target_ip_list`.

    Raises:
        TypeError: If a setting has the wrong type.
        ValueError: If the configuration cannot be converted without guessing,
            see `convert_legacy_targets`.
    """
    if LEGACY_TARGETS_KEY not in config:
        return config

    convert_legacy_targets(config)
    path = Path(config_json_path).resolve()
    try:
        backup = _backup_path(path)
        shutil.copy2(path, backup)
        write_config_json(config_json_path, config)
    except OSError as e:
        core_logger.info(
            f"Converted `{LEGACY_TARGETS_KEY}` to the network "
            f"{DEFAULT_NETWORK_NAME!r}, but {path} could not be updated ({e}). "
            "The converted setting is used until the file is changed."
        )
    else:
        core_logger.info(
            f"Converted `{LEGACY_TARGETS_KEY}` to the network "
            f"{DEFAULT_NETWORK_NAME!r} in {path}. The old file is saved as {backup}."
        )
    return config
