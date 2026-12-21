"""Server-side validation of user-controlled settings."""

import math
import re
from ipaddress import IPv4Address

MAX_TARGETS = 1024
MIN_WORKERS = 1
MAX_WORKERS = 64
MAX_ARP_NOISE_LIMIT = 10_000.0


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
