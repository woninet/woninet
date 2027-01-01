"""Detect devices that changed their IP address, for example through DHCP."""

from woninet.core.models import Device


def find_address_moves(
    before: list[Device], scanned: list[Device], monitored: set[str]
) -> list[tuple[str, str, str]]:
    """
    Compare the stored devices with the results of one complete scan.

    A MAC address has moved to address B only when:
        - it answers on exactly one address, B;
        - no stored record already has this MAC at B.

    The old address is the most recently seen record with this MAC. It may be
    silent or answered by another device, so reused and swapped addresses are
    handled. A MAC that answers on two addresses at once is never moved.

    Args:
        before (list[Device]): Stored devices as they were before the scan.
        scanned (list[Device]): Devices returned by the scan.
        monitored (set[str]): Addresses that the scan was meant to check.

    Returns:
        list[tuple[str, str, str]]: `(old_ip, new_ip, mac)` for each move.
    """
    checked = {device.ip for device in scanned}
    answering = {device.ip: device.mac for device in scanned if device.reachable}
    addresses_by_mac: dict[str, set[str]] = {}
    for ip, mac in answering.items():
        if mac:
            addresses_by_mac.setdefault(mac, set()).add(ip)

    moves = []
    for mac, addresses in addresses_by_mac.items():
        if len(addresses) != 1:
            continue
        new_ip = next(iter(addresses))
        owners = [record for record in before if record.mac == mac]
        if not owners or any(record.ip == new_ip for record in owners):
            continue
        old_ip = max(owners, key=lambda record: record.last_seen).ip
        # A monitored address without a result is unknown, not free.
        if old_ip in monitored and old_ip not in checked:
            continue
        # An address that answers without a MAC may still be this device.
        if old_ip in answering and answering[old_ip] is None:
            continue
        moves.append((old_ip, new_ip, mac))
    return moves
