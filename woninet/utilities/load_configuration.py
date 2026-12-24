import json

from woninet.utilities.config_file import migrate_legacy_config
from woninet.utilities.create_configuration import create_config_json


def load_config_json(config_json_path: str) -> dict:
    """
    Load the application's JSON configuration file.

    If the configuration file does not exist, create a default one and
    load it again. A file from an earlier version that still has
    `target_ip_list` is upgraded to `networks` first, and the old file is
    kept as a backup.

    Args:
        config_json_path (str): Path to the configuration JSON file.

    Returns:
        dict: Parsed configuration data.

    Raises:
        TypeError: If an old setting has the wrong type.
        ValueError: If the old and the new target settings conflict.
    """
    try:
        with open(config_json_path) as file:
            config = json.load(file)
    except FileNotFoundError:
        create_config_json(config_json_path)

        with open(config_json_path) as file:
            config = json.load(file)
    return migrate_legacy_config(config_json_path, config)
