import json
import os
import shutil
import tempfile
from pathlib import Path

from woninet.utilities.validation import (
    validate_arp_noise_limit,
    validate_availability_retention,
    validate_max_workers,
    validate_metric_retention,
    validate_networks,
)


def update_config_json(
    config_json_path: str,
    max_workers: int | None,
    arp_noise_limit: float | None,
    target_ip_list: list[str] | None,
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
        target_ip_list (list[str] | None): Target IP addresses to scan, `[]` to
            stop scanning, or `None` to leave the current value unchanged.
        metric_retention_days (int | None): Number of days to retain metric data, or
            `None` to leave the current value unchanged.
        availability_retention_days (int | None): Number of days to retain availability data, or
            `None` to leave the current value unchanged.

    Raises:
        ValueError: If a value is invalid. The file is then left untouched.
    """
    path = Path(config_json_path).resolve()
    with open(path) as file:
        config_file = json.load(file)

    if max_workers is not None:
        config_file["monitoring"]["max_workers"] = validate_max_workers(max_workers)
    if arp_noise_limit is not None:
        config_file["monitoring"]["arp_noise_limit"] = validate_arp_noise_limit(
            arp_noise_limit
        )
    if target_ip_list is not None:
        validate_networks(config_file.get("networks"), target_ip_list)
        config_file["target_ip_list"] = target_ip_list
    if metric_retention_days is not None:
        config_file["database"]["metric_retention_days"] = validate_metric_retention(
            metric_retention_days
        )
    if availability_retention_days is not None:
        config_file["database"]["availability_retention_days"] = (
            validate_availability_retention(availability_retention_days)
        )

    # Write a temporary file first so a crash cannot leave half a configuration.
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w") as file:
            json.dump(config_file, file, indent=4)
            file.flush()
            os.fsync(file.fileno())
        shutil.copymode(path, temporary)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
