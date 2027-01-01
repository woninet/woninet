"""Find addresses that belong to this machine, so it never probes itself."""

import socket
from collections.abc import Iterable
from ipaddress import IPv4Address

# Reserved for documentation (RFC 5737); no machine owns this address.
_UNOWNED_ADDRESS = "192.0.2.254"


def _can_bind(ip: str) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind((ip, 0))
    except OSError:
        return False
    return True


def find_local_addresses(addresses: Iterable[str]) -> frozenset[str]:
    """
    Return the given IPv4 addresses that are loopback or assigned to this machine.

    An address belongs to this machine when a socket can bind to it. This needs
    no extra package and works on Linux, macOS and Windows. If the system lets
    sockets bind to addresses it does not own (Linux `ip_nonlocal_bind`), the
    test proves nothing, so only loopback addresses are reported.

    Args:
        addresses (Iterable[str]): IPv4 addresses to check.

    Returns:
        frozenset[str]: The addresses that belong to this machine.
    """
    bind_is_reliable = not _can_bind(_UNOWNED_ADDRESS)
    found = set()
    for ip in addresses:
        try:
            address = IPv4Address(ip.strip())
        except ValueError:
            continue
        if address.is_loopback or (bind_is_reliable and _can_bind(str(address))):
            found.add(ip)
    return frozenset(found)
