import json

from woninet.utilities.create_configuration import create_config_json


def load_config_json(config_json_path: str) -> dict:
    """
    Load the application's JSON configuration file.

    If the configuration file does not exist, create a default one and
    load it again.

    Args:
        config_json_path (str): Path to the configuration JSON file.

    Returns:
        dict: Parsed configuration data.
    """
    try:
        with open(config_json_path) as file:
            config = json.load(file)
        return config
    except FileNotFoundError:
        create_config_json(config_json_path)

        with open(config_json_path) as file:
            config = json.load(file)
        return config
