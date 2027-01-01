"""
Tests for MAC tracking: recording identity changes and following devices that
change IP address (for example through DHCP).
"""

from datetime import datetime, timedelta

import pytest

import woninet.utilities.logger  # noqa: F401  (adds Logger.security)
from woninet.core.address_moves import find_address_moves
from woninet.core.engine import NetworkMonitorCore
from woninet.core.models import Device
from woninet.core.storage import StorageEngine

NOW = datetime(2026, 12, 18, 12, 0)
MAC_A = "aa:aa:aa:aa:aa:aa"
MAC_B = "bb:bb:bb:bb:bb:bb"
MAC_C = "cc:cc:cc:cc:cc:cc"


def record(ip, mac, age=0):
    """A device as stored in the database before a scan."""
    device = Device(ip)
    device.mac = mac
    device.last_seen = NOW - timedelta(minutes=age)
    return device


def scanned(ip, mac, up=True):
    """A device as returned by one scan."""
    device = Device(ip)
    device.mac = mac
    device.reachable = up
    return device


def stored(storage, ip, mac, age=0):
    device = Device(ip)
    device.mac, device.latency, device.packet_loss, device.jitter = mac, 1.0, 0.0, 0.0
    device.last_seen = NOW - timedelta(minutes=age)
    storage.store_device(device)


@pytest.fixture
def storage(db_session):
    return StorageEngine(session_factory=lambda: db_session)


def ids(storage):
    return {d.ip: d.mac for d in storage.list_device_history()}


# --- Deciding which devices moved ---------------------------------------------


def test_device_that_answers_only_on_a_new_address_moved():
    before = [record("10.0.0.10", MAC_A)]
    result = [scanned("10.0.0.10", None, up=False), scanned("10.0.0.20", MAC_A)]
    moves = find_address_moves(before, result, {"10.0.0.10", "10.0.0.20"})
    assert moves == [("10.0.0.10", "10.0.0.20", MAC_A)]


def test_old_address_taken_by_another_device_still_counts_as_a_move():
    before = [record("10.0.0.10", MAC_A)]
    result = [scanned("10.0.0.10", MAC_C), scanned("10.0.0.20", MAC_A)]
    moves = find_address_moves(before, result, {"10.0.0.10", "10.0.0.20"})
    assert moves == [("10.0.0.10", "10.0.0.20", MAC_A)]


def test_devices_that_swapped_addresses_both_move():
    before = [record("10.0.0.10", MAC_A), record("10.0.0.20", MAC_B)]
    result = [scanned("10.0.0.10", MAC_B), scanned("10.0.0.20", MAC_A)]
    moves = find_address_moves(before, result, {"10.0.0.10", "10.0.0.20"})
    assert sorted(moves) == [
        ("10.0.0.10", "10.0.0.20", MAC_A),
        ("10.0.0.20", "10.0.0.10", MAC_B),
    ]


def test_mac_answering_on_two_new_addresses_is_not_moved():
    before = [record("10.0.0.10", MAC_A)]
    result = [
        scanned("10.0.0.10", None, up=False),
        scanned("10.0.0.20", MAC_A),
        scanned("10.0.0.30", MAC_A),
    ]
    monitored = {"10.0.0.10", "10.0.0.20", "10.0.0.30"}
    assert find_address_moves(before, result, monitored) == []


def test_address_already_recorded_with_the_mac_is_not_a_move():
    before = [record("10.0.0.10", MAC_A), record("10.0.0.20", MAC_A)]
    result = [scanned("10.0.0.10", None, up=False), scanned("10.0.0.20", MAC_A)]
    assert find_address_moves(before, result, {"10.0.0.10", "10.0.0.20"}) == []


def test_most_recently_seen_record_moves_when_several_share_the_mac():
    before = [record("10.0.0.10", MAC_A, age=90), record("10.0.0.20", MAC_A, age=5)]
    result = [scanned("10.0.0.30", MAC_A)]
    moves = find_address_moves(before, result, {"10.0.0.30"})
    assert moves == [("10.0.0.20", "10.0.0.30", MAC_A)]


def test_old_address_that_was_not_checked_is_unknown_not_free():
    before = [record("10.0.0.10", MAC_A)]
    result = [scanned("10.0.0.20", MAC_A)]  # 10.0.0.10 is monitored but has no result
    assert find_address_moves(before, result, {"10.0.0.10", "10.0.0.20"}) == []


def test_old_address_that_answers_without_a_mac_is_not_moved():
    before = [record("10.0.0.10", MAC_A)]
    result = [scanned("10.0.0.10", None), scanned("10.0.0.20", MAC_A)]
    assert find_address_moves(before, result, {"10.0.0.10", "10.0.0.20"}) == []


def test_unknown_mac_and_silent_hosts_are_ignored():
    before = [record("10.0.0.10", MAC_A)]
    result = [scanned("10.0.0.20", MAC_C), scanned("10.0.0.10", None, up=False)]
    assert find_address_moves(before, result, {"10.0.0.10", "10.0.0.20"}) == []


# --- Recording identity -------------------------------------------------------


def test_mac_change_is_recorded_and_logged(storage, caplog):
    stored(storage, "192.0.2.10", MAC_A)
    stored(storage, "192.0.2.10", MAC_B)
    assert storage.fetch_device_info("192.0.2.10").mac == MAC_B
    assert "MAC of 192.0.2.10 changed" in caplog.text


def test_reused_mac_does_not_erase_another_device(storage, caplog):
    stored(storage, "192.0.2.10", MAC_A)
    stored(storage, "192.0.2.66", MAC_A)
    assert ids(storage) == {"192.0.2.10": MAC_A, "192.0.2.66": MAC_A}
    assert "is also recorded for" in caplog.text


def test_unknown_ip_never_overwrites_a_record_with_the_same_mac(storage):
    stored(storage, "192.0.2.10", MAC_A)
    stored(storage, "192.0.2.11", MAC_A)
    assert set(ids(storage)) == {"192.0.2.10", "192.0.2.11"}


# --- Moving records -----------------------------------------------------------


def row_ids(storage):
    with storage.session_factory() as session:
        from woninet.database.tables import DeviceTable

        return {row.ip: row.id for row in session.query(DeviceTable)}


def test_move_keeps_the_record_and_replaces_the_one_at_the_new_address(storage):
    stored(storage, "10.0.0.10", MAC_A, age=10)
    stored(storage, "10.0.0.20", MAC_A, age=0)
    before = row_ids(storage)
    moved = storage.move_devices([("10.0.0.10", "10.0.0.20")])
    assert moved == [("10.0.0.10", "10.0.0.20")]
    assert row_ids(storage) == {"10.0.0.20": before["10.0.0.10"]}
    assert storage.fetch_device_info("10.0.0.20").mac == MAC_A


def test_swapped_records_keep_their_identities(storage):
    stored(storage, "10.0.0.10", MAC_B)  # already rewritten by the scan
    stored(storage, "10.0.0.20", MAC_A)
    before = row_ids(storage)
    storage.move_devices([("10.0.0.10", "10.0.0.20"), ("10.0.0.20", "10.0.0.10")])
    after = row_ids(storage)
    assert after == {"10.0.0.20": before["10.0.0.10"], "10.0.0.10": before["10.0.0.20"]}


def test_moves_with_a_missing_record_are_ignored(storage):
    stored(storage, "10.0.0.10", MAC_A)
    assert storage.move_devices([("10.0.0.10", "10.0.0.99")]) == []
    assert ids(storage) == {"10.0.0.10": MAC_A}


def test_move_updates_state_from_the_new_address(storage):
    stored(storage, "10.0.0.10", MAC_A, age=30)
    stored(storage, "10.0.0.20", MAC_A, age=0)
    storage.move_devices([("10.0.0.10", "10.0.0.20")])
    device = storage.fetch_device_info("10.0.0.20")
    assert device.last_seen == NOW


# --- Moving during a scan -----------------------------------------------------


def core_for(storage):
    core = NetworkMonitorCore.__new__(NetworkMonitorCore)
    core.storage = storage
    return core


def test_scan_moves_the_record_logs_it_and_forgets_the_cached_mac(storage, caplog):
    stored(storage, "10.0.0.10", MAC_A, age=10)
    before = storage.list_device_history()  # read before the scan stores results
    stored(storage, "10.0.0.20", MAC_A)
    first_id = row_ids(storage)["10.0.0.10"]
    candidates = {"10.0.0.10": Device("10.0.0.10"), "10.0.0.20": Device("10.0.0.20")}
    candidates["10.0.0.10"].mac = MAC_A
    result = [scanned("10.0.0.10", None, up=False), scanned("10.0.0.20", MAC_A)]

    core_for(storage).migrate_moved_devices(before, result, candidates)

    assert row_ids(storage) == {"10.0.0.20": first_id}
    assert candidates["10.0.0.10"].mac is None
    assert f"MAC {MAC_A} moved from 10.0.0.10 to 10.0.0.20" in caplog.text


def test_scan_keeps_a_device_that_took_over_the_left_address(storage):
    stored(storage, "10.0.0.10", MAC_A, age=10)
    before = storage.list_device_history()  # read before the scan stores results
    stored(storage, "10.0.0.20", MAC_A)
    owner_id = row_ids(storage)["10.0.0.10"]
    newcomer = scanned("10.0.0.10", MAC_C)
    newcomer.latency, newcomer.packet_loss, newcomer.jitter = 1.0, 0.0, 0.0
    candidates = {ip: Device(ip) for ip in ("10.0.0.10", "10.0.0.20")}

    core_for(storage).migrate_moved_devices(
        before, [newcomer, scanned("10.0.0.20", MAC_A)], candidates
    )

    after = row_ids(storage)
    assert after["10.0.0.20"] == owner_id
    assert after["10.0.0.10"] != owner_id
    assert ids(storage) == {"10.0.0.10": MAC_C, "10.0.0.20": MAC_A}


def test_scan_without_a_move_changes_nothing(storage):
    stored(storage, "10.0.0.10", MAC_A)
    before = row_ids(storage)
    candidates = {"10.0.0.10": Device("10.0.0.10")}
    core_for(storage).migrate_moved_devices(
        storage.list_device_history(), [scanned("10.0.0.10", MAC_A)], candidates
    )
    assert row_ids(storage) == before
