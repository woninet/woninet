import json
from pathlib import Path

from woninet.utilities.config_file import convert_legacy_targets, write_config_json
from woninet.utilities.validation import (
    normalize_networks,
    validate_arp_noise_limit,
    validate_availability_retention,
    validate_max_workers,
    validate_metric_retention,
)


def update_config_json(
    config_json_path: str,
    max_workers: int | None,
    arp_noise_limit: float | None,
    networks: list[dict] | None,
    metric_retention_days: int | None = None,
    availability_retention_days: int | None = None,
) -> None:
    """
    Validate the supplied values, then atomically update the configuration file.

    Args:
        config_json_path: Path of the configuration JSON file.
        max_workers (int | None): Maximum number of worker threads, or
            `None` to leave the current value unchanged.
        arp_noise_limit (float | None): ARP noise limit, or `None` to
            leave the current value unchanged.
        networks (list[dict] | None): The complete list of networks, which replaces
            the saved one, `[]` to stop scanning, or `None` to leave the current
            value unchanged. Each network is a dict with `name` and `targets`, and
            optionally `source` and `interval`.
        metric_retention_days (int | None): Number of days to retain metric data, or
            `None` to leave the current value unchanged.
        availability_retention_days (int | None): Number of days to retain availability data, or
            `None` to leave the current value unchanged.

    Raises:
        ValueError: If a value is invalid. The file is then left untouched.
        TypeError: If a value has the wrong type. The file is then left untouched.
    """
    path = Path(config_json_path).resolve()
    with open(path) as file:
        config_file = json.load(file)

    # Never write a file that has both the old and the new target setting.
    convert_legacy_targets(config_file)

    if max_workers is not None:
        config_file["monitoring"]["max_workers"] = validate_max_workers(max_workers)
    if arp_noise_limit is not None:
        config_file["monitoring"]["arp_noise_limit"] = validate_arp_noise_limit(
            arp_noise_limit
        )
    if networks is not None:
        config_file["networks"] = normalize_networks(networks)
    if metric_retention_days is not None:
        config_file["database"]["metric_retention_days"] = validate_metric_retention(
            metric_retention_days
        )
    if availability_retention_days is not None:
        config_file["database"]["availability_retention_days"] = (
            validate_availability_retention(availability_retention_days)
        )

    write_config_json(config_json_path, config_file)
