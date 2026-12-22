"""Server-side validation of user-controlled settings."""

import math
import re
from ipaddress import IPv4Address

from woninet.core.models import Network

MAX_TARGETS = 1024
MIN_WORKERS = 1
MAX_WORKERS = 64
MAX_ARP_NOISE_LIMIT = 10_000.0
MAX_INTERVAL = 3600.0  # Devices unseen for an hour are marked offline.
MAX_NETWORK_NAME_LENGTH = 64
DEFAULT_NETWORK_NAME = "default"
NETWORK_KEYS = {"name", "targets", "source", "interval"}


def validate_max_workers(value) -> int:
    """Return the worker count as an integer within the accepted range."""
    workers = int(value)
    if not MIN_WORKERS <= workers <= MAX_WORKERS:
        raise ValueError(f"max_workers must be {MIN_WORKERS}-{MAX_WORKERS}.")
    return workers


def validate_arp_noise_limit(value) -> float:
    """Return the ARP noise limit as a finite, non-negative number."""
    limit = float(value)
    if not math.isfinite(limit) or not 0 <= limit <= MAX_ARP_NOISE_LIMIT:
        raise ValueError(f"arp_noise_limit must be 0-{MAX_ARP_NOISE_LIMIT:.0f}.")
    return limit


def validate_metric_retention(value) -> int:
    """Return the metric retention days as a non-negative integer."""
    if value is None:
        return 0
    value = int(value)
    if not isinstance(value, int) or value < 0:
        raise ValueError("metric_retention_days must be a non-negative integer.")
    return value


def validate_availability_retention(value) -> int:
    """Return the availability retention days as a non-negative integer."""
    if value is None:
        return 0
    value = int(value)
    if not isinstance(value, int) or value < 0:
        raise ValueError("availability_retention_days must be a non-negative integer.")
    return value


def expand_targets(entries: list[str]) -> list[str]:
    """
    Expand IPv4 addresses and last-octet ranges into unique addresses.

    Bounds are checked before any list is built, so a huge range cannot
    exhaust memory. IPv6 (including zone IDs) is rejected.

    Raises:
        ValueError: If an entry is invalid or there are too many targets.
    """
    if not isinstance(entries, list):
        raise TypeError("target_ip_list must be a list.")

    addresses: dict[str, None] = {}  # insertion-ordered set
    for entry in entries:
        if not isinstance(entry, str):
            raise TypeError("Every target must be a string.")
        start_text, dash, end_text = entry.strip().partition("-")
        try:
            start = IPv4Address(start_text)
        except ValueError:
            raise ValueError(f"Invalid IPv4 address or range: {entry[:60]!r}")
        if start.is_multicast or start.is_unspecified or start.is_reserved:
            raise ValueError(f"Address cannot be monitored: {start}")

        base, first_text = start_text.rsplit(".", maxsplit=1)
        first = last = int(first_text)
        if dash:
            if not re.fullmatch(r"[0-9]{1,3}", end_text):
                raise ValueError(f"Invalid range end: {entry[:60]!r}")
            last = int(end_text)
        if not first <= last <= 255:
            raise ValueError(f"Range must end between {first} and 255.")

        for octet in range(first, last + 1):
            addresses[f"{base}.{octet}"] = None
        if len(addresses) > MAX_TARGETS:
            raise ValueError(f"At most {MAX_TARGETS} targets are allowed.")

    return list(addresses)


def validate_interval(value) -> float:
    """Return a scan interval in seconds, where 0 means every cycle."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("interval must be a number.")
    interval = float(value)
    if not math.isfinite(interval) or not 0 <= interval <= MAX_INTERVAL:
        raise ValueError(f"interval must be 0-{MAX_INTERVAL:.0f} seconds.")
    return interval


def validate_source(value) -> str:
    """Return a usable IPv4 source address."""
    if not isinstance(value, str):
        raise TypeError("source must be a string.")
    try:
        address = IPv4Address(value.strip())
    except ValueError:
        raise ValueError(f"Invalid source address: {value[:60]!r}")
    if address.is_multicast or address.is_unspecified or address.is_reserved:
        raise ValueError(f"Address cannot be used as a source: {address}")
    return str(address)


def validate_networks(
    networks: list[dict] | None, target_ip_list: list[str] | None = None
) -> list[Network]:
    """
    Validate `networks` together with the plain `target_ip_list`.

    A non-empty `target_ip_list` becomes a network named `default` that has no
    source address and no interval. An address may belong to one network only,
    so that it always has a single source and a single schedule.

    Raises:
        ValueError: If a value is invalid, a name or address is repeated, or
            there are too many targets.
        TypeError: If a value has the wrong type.
    """
    if networks is None:
        networks = []
    if not isinstance(networks, list):
        raise TypeError("networks must be a list.")

    result: list[Network] = []
    names: set[str] = set()
    owners: dict[str, str] = {}

    def add(name: str, targets, source, interval) -> None:
        if name in names:
            raise ValueError(f"Network name is used twice: {name[:60]!r}")
        if not isinstance(targets, list):
            raise TypeError(f"Network {name[:60]!r} needs a list of targets.")
        addresses = expand_targets(targets)
        if not addresses:
            raise ValueError(f"Network {name[:60]!r} has no targets.")
        for address in addresses:
            if address in owners:
                raise ValueError(
                    f"Address {address} is in networks "
                    f"{owners[address][:60]!r} and {name[:60]!r}."
                )
            owners[address] = name
        if len(owners) > MAX_TARGETS:
            raise ValueError(f"At most {MAX_TARGETS} targets are allowed.")
        names.add(name)
        result.append(
            Network(
                name=name,
                targets=tuple(addresses),
                source=None if source is None else validate_source(source),
                interval=0.0 if interval is None else validate_interval(interval),
            )
        )

    if target_ip_list:
        add(DEFAULT_NETWORK_NAME, target_ip_list, None, None)

    for entry in networks:
        if not isinstance(entry, dict):
            raise TypeError("Every network must be an object.")
        unknown = set(entry) - NETWORK_KEYS
        if unknown:
            raise ValueError(f"Unknown network setting: {sorted(map(str, unknown))}")
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Every network needs a name.")
        name = name.strip()
        if len(name) > MAX_NETWORK_NAME_LENGTH:
            raise ValueError(
                f"Network names are limited to {MAX_NETWORK_NAME_LENGTH} characters."
            )
        add(name, entry.get("targets"), entry.get("source"), entry.get("interval"))

    return result
