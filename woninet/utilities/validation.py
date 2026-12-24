"""Server-side validation of user-controlled settings."""

import math
import re
from ipaddress import IPv4Address

from woninet.core.models import Network

MAX_TARGETS = 1024
MAX_NETWORKS = 64
MIN_WORKERS = 1
MAX_WORKERS = 64
MAX_ARP_NOISE_LIMIT = 10_000.0
MAX_INTERVAL = 3600.0  # Devices unseen for an hour are marked offline.
MAX_NETWORK_NAME_LENGTH = 64
NETWORK_KEYS = {"name", "targets", "source", "interval"}


def validate_max_workers(value) -> int:
    """Return the worker count as an integer within the accepted range."""
    if value is None:
        raise TypeError("Missing `max_workers` in `config.json`.")
    workers = int(value)
    if not MIN_WORKERS <= workers <= MAX_WORKERS:
        raise ValueError(f"max_workers must be {MIN_WORKERS}-{MAX_WORKERS}.")
    return workers


def validate_arp_noise_limit(value) -> float:
    """Return the ARP noise limit as a finite, non-negative number."""
    if value is None:
        raise TypeError("Missing `arp_noise_limit` in `config.json`.")
    limit = float(value)
    if not math.isfinite(limit) or not 0 <= limit <= MAX_ARP_NOISE_LIMIT:
        raise ValueError(f"arp_noise_limit must be 0-{MAX_ARP_NOISE_LIMIT:.0f}.")
    return limit


def validate_metric_retention(value) -> int:
    """Return the metric retention days as a non-negative integer."""
    if value is None:
        raise TypeError("Missing `metric_retention_days` in `config.json`.")
    value = int(value)
    if not isinstance(value, int) or value < 0:
        raise ValueError("metric_retention_days must be a non-negative integer.")
    return value


def validate_availability_retention(value) -> int:
    """Return the availability retention days as a non-negative integer."""
    if value is None:
        raise TypeError("Missing `availability_retention_days` in `config.json`.")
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
        raise TypeError("targets must be a list.")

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


def parse_targets(value) -> list[str]:
    """
    Return the targets of a network as a list of stripped entries.

    Args:
        value: A list of addresses or ranges, or a comma-separated string of
            them (a form that hand-edited files may use).

    Raises:
        TypeError: If `value` is neither a list nor a string.
    """
    if isinstance(value, str):
        return [entry.strip() for entry in value.split(",") if entry.strip()]
    if isinstance(value, list):
        return [entry.strip() if isinstance(entry, str) else entry for entry in value]
    raise TypeError("targets must be a list of addresses or ranges.")


def _validate_networks(networks) -> list[tuple[dict, Network]]:
    """
    Validate the `networks` setting.

    Returns:
        list[tuple[dict, Network]]: For every network, its cleaned setting as
        stored in `config.json` (ranges kept as the user wrote them) and the
        `Network` with the expanded addresses.

    Raises:
        TypeError: If a value has the wrong type.
        ValueError: If a value is invalid, a name or address is repeated, or
            there are too many networks or targets.
    """
    if networks is None:
        networks = []
    if not isinstance(networks, list):
        raise TypeError("networks must be a list.")
    if len(networks) > MAX_NETWORKS:
        raise ValueError(f"At most {MAX_NETWORKS} networks are allowed.")

    result: list[tuple[dict, Network]] = []
    owners: dict[str, str] = {}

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
        if any(name == network.name for _, network in result):
            raise ValueError(f"Network name is used twice: {name[:60]!r}")

        # A network without targets is valid: it scans nothing.
        entries = parse_targets(entry.get("targets"))
        addresses = expand_targets(entries)
        for address in addresses:
            if address in owners:
                raise ValueError(
                    f"Address {address} is in networks "
                    f"{owners[address][:60]!r} and {name[:60]!r}."
                )
            owners[address] = name
        if len(owners) > MAX_TARGETS:
            raise ValueError(f"At most {MAX_TARGETS} targets are allowed.")

        source = entry.get("source")
        if isinstance(source, str) and not source.strip():
            source = None  # A blank field means "let the system choose".
        source = None if source is None else validate_source(source)
        interval = entry.get("interval")
        interval = 0.0 if interval is None else validate_interval(interval)

        cleaned: dict = {"name": name, "targets": entries}
        if source is not None:
            cleaned["source"] = source
        if interval:
            cleaned["interval"] = interval
        result.append(
            (
                cleaned,
                Network(
                    name=name,
                    targets=tuple(addresses),
                    source=source,
                    interval=interval,
                ),
            )
        )

    return result


def validate_networks(networks: list[dict] | None) -> list[Network]:
    """
    Validate the `networks` setting and expand it into `Network` objects.

    An address may belong to one network only, so that it always has a single
    source and a single schedule. The 1024-address limit covers all networks.

    Args:
        networks (list[dict] | None): Networks as written in `config.json`, each
            with `name` and `targets`, and optionally `source` and `interval`.
            `None` is the same as an empty list.

    Returns:
        list[Network]: The networks, with their targets expanded to addresses.

    Raises:
        TypeError: If a value has the wrong type.
        ValueError: If a value is invalid, a name or address is repeated, or
            there are too many networks or targets.
    """
    return [network for _, network in _validate_networks(networks)]


def normalize_networks(networks: list[dict] | None) -> list[dict]:
    """
    Validate the `networks` setting and return it in the form saved to
    `config.json`.

    Names are stripped, targets are a list of strings (ranges are not expanded),
    and `source` and `interval` are left out when they have their default value.

    Args:
        networks (list[dict] | None): Networks as submitted by a user or read
            from `config.json`.

    Returns:
        list[dict]: Cleaned networks.

    Raises:
        TypeError: If a value has the wrong type.
        ValueError: If a value is invalid, a name or address is repeated, or
            there are too many networks or targets.
    """
    return [cleaned for cleaned, _ in _validate_networks(networks)]
