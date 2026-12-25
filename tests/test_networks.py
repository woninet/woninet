"""
Tests for networks (source address and interval per group of targets) and for
skipping this machine's own addresses. No packet is sent: probes are stubbed.
"""

import json
import logging
import re
import subprocess
from pathlib import Path

import pytest
from icmplib import SocketPermissionError

from woninet import main
from woninet.core import collectors
from woninet.core import engine as core_engine
from woninet.core.models import Device, PingResult
from woninet.utilities import local_addresses
from woninet.utilities import ping as ping_module
from woninet.utilities.create_configuration import create_config_json
from woninet.utilities.update_configuration import update_config_json
from woninet.utilities.validation import (
    MAX_TARGETS,
    normalize_networks,
    parse_targets,
    validate_networks,
)

OFFICE = {"name": "office", "targets": ["192.0.2.10-12"], "source": "127.0.0.1"}


def default_network(*targets):
    """The network a fresh configuration has."""
    return {"name": "default", "targets": list(targets)}


# --- Validation --------------------------------------------------------------


def test_network_defaults():
    (network,) = validate_networks([{"name": "lab", "targets": ["192.0.2.1"]}])
    assert (network.name, network.targets) == ("lab", ("192.0.2.1",))
    assert network.source is None
    assert network.interval == 0


def test_network_settings_are_kept():
    (network,) = validate_networks([{**OFFICE, "interval": 30}])
    assert network.source == "127.0.0.1"
    assert network.interval == 30
    assert network.targets == ("192.0.2.10", "192.0.2.11", "192.0.2.12")


def test_a_network_without_targets_is_valid_and_scans_nothing():
    (network,) = validate_networks([default_network()])
    assert (network.name, network.targets) == ("default", ())


def test_no_networks_is_valid():
    assert validate_networks(None) == []
    assert validate_networks([]) == []


def test_targets_may_be_a_comma_separated_string():
    (network,) = validate_networks(
        [{"name": "lab", "targets": "192.0.2.1, 192.0.2.5-6,"}]
    )
    assert network.targets == ("192.0.2.1", "192.0.2.5", "192.0.2.6")


def test_parse_targets_strips_entries():
    assert parse_targets(" a , b,, ") == ["a", "b"]
    assert parse_targets([" a ", "b"]) == ["a", "b"]
    with pytest.raises(TypeError):
        parse_targets(5)


def test_a_blank_source_means_the_system_chooses():
    (network,) = validate_networks([{"name": "lab", "targets": [], "source": "  "}])
    assert network.source is None


def test_normalized_networks_keep_ranges_and_leave_out_defaults():
    saved = normalize_networks(
        [
            {
                "name": " office ",
                "targets": [" 192.0.2.10-12 ", "192.0.2.50"],
                "source": "127.0.0.1",
                "interval": 30,
            },
            {"name": "lab", "targets": "192.0.2.60", "source": None, "interval": 0},
        ]
    )
    assert saved == [
        {
            "name": "office",
            "targets": ["192.0.2.10-12", "192.0.2.50"],
            "source": "127.0.0.1",
            "interval": 30.0,
        },
        {"name": "lab", "targets": ["192.0.2.60"]},
    ]
    assert normalize_networks(None) == []


def test_there_is_a_limit_of_networks():
    many = [{"name": str(i), "targets": []} for i in range(65)]
    with pytest.raises(ValueError, match="At most 64 networks"):
        validate_networks(many)
    assert len(validate_networks(many[:64])) == 64


@pytest.mark.parametrize(
    "networks",
    [
        "office",
        ["office"],
        [{"targets": ["192.0.2.1"]}],  # no name
        [{"name": " ", "targets": ["192.0.2.1"]}],
        [{"name": "a" * 65, "targets": ["192.0.2.1"]}],
        [{"name": "lab"}],  # no targets
        [{"name": "lab", "targets": None}],
        [{"name": "lab", "targets": 5}],
        [{"name": "lab", "targets": [5]}],
        [{"name": "lab", "targets": ["192.0.2.1"], "sourse": "127.0.0.1"}],
        [{"name": "lab", "targets": ["192.0.2.1"], "source": "not-an-ip"}],
        [{"name": "lab", "targets": ["192.0.2.1"], "source": "224.0.0.1"}],
        [{"name": "lab", "targets": ["192.0.2.1"], "source": "0.0.0.0"}],
        [{"name": "lab", "targets": ["192.0.2.1"], "source": 7}],
        [{"name": "lab", "targets": ["192.0.2.1"], "interval": -1}],
        [{"name": "lab", "targets": ["192.0.2.1"], "interval": 3601}],
        [{"name": "lab", "targets": ["192.0.2.1"], "interval": float("nan")}],
        [{"name": "lab", "targets": ["192.0.2.1"], "interval": "30"}],
        [{"name": "lab", "targets": ["192.0.2.1"], "interval": True}],
        [{"name": "lab", "targets": ["192.0.2.1"]}] * 2,  # same name
        [
            {"name": "a", "targets": ["192.0.2.1-5"]},
            {"name": "b", "targets": ["192.0.2.5"]},  # same address
        ],
    ],
)
def test_invalid_networks_are_rejected(networks):
    with pytest.raises((ValueError, TypeError)):
        validate_networks(networks)


def test_target_limit_covers_all_networks():
    half = MAX_TARGETS // 2 + 1
    first = [f"10.0.{i}.1-255" for i in range(half // 255 + 1)]
    second = [f"10.1.{i}.1-255" for i in range(half // 255 + 1)]
    with pytest.raises(ValueError, match="At most"):
        validate_networks(
            [
                {"name": "a", "targets": first},
                {"name": "b", "targets": second},
            ]
        )


# --- Local addresses ---------------------------------------------------------


def test_loopback_addresses_are_local():
    found = local_addresses.find_local_addresses(["127.0.0.1", "127.5.5.5"])
    assert found == {"127.0.0.1", "127.5.5.5"}


def test_foreign_and_invalid_addresses_are_not_local():
    assert not local_addresses.find_local_addresses(["192.0.2.1", "8.8.8.8", "bad"])


def test_bind_test_is_ignored_when_every_address_can_be_bound(monkeypatch):
    """With `ip_nonlocal_bind`, a successful bind proves nothing."""
    monkeypatch.setattr(local_addresses, "_can_bind", lambda ip: True)
    assert local_addresses.find_local_addresses(["127.0.0.1", "192.0.2.1"]) == {
        "127.0.0.1"
    }


def test_assigned_address_is_local(monkeypatch):
    monkeypatch.setattr(local_addresses, "_can_bind", lambda ip: ip == "192.0.2.77")
    assert local_addresses.find_local_addresses(["192.0.2.77", "192.0.2.78"]) == {
        "192.0.2.77"
    }


# --- Collector ---------------------------------------------------------------


@pytest.fixture
def probes(monkeypatch):
    """Record the arguments of every ICMP probe instead of sending it."""
    calls = []

    def fake_ping(**kwargs):
        calls.append(kwargs)
        return PingResult(1.0, 0.0, 0.0)

    monkeypatch.setattr(collectors, "ping", fake_ping)
    monkeypatch.setattr(collectors, "ping_method", "icmplib")
    monkeypatch.setattr(collectors, "read_arp_table", dict)
    return calls


def scan(devices, local_ip=None, **kwargs):
    candidates = {ip: Device(ip) for ip in devices}
    return list(collectors.PingCollector().collect(candidates, local_ip, [], **kwargs))


def test_probes_have_no_source_by_default(probes):
    scan(["192.0.2.10", "192.0.2.11"], local_ip="198.51.100.5")
    assert len(probes) == 2
    assert all(call["source"] is None for call in probes)


def test_probes_use_the_source_of_their_network(probes):
    scan(
        ["192.0.2.10", "192.0.2.11"],
        sources={"192.0.2.10": "10.0.1.5"},
    )
    sources = {call["address"]: call["source"] for call in probes}
    assert sources == {"192.0.2.10": "10.0.1.5", "192.0.2.11": None}


def test_count_stays_two_so_jitter_can_be_measured(probes):
    scan(["192.0.2.10"])
    assert probes[0]["count"] == 2


def test_loopback_targets_are_not_probed(probes):
    results = scan(["127.0.0.1", "127.0.0.2", "192.0.2.10"])
    assert [call["address"] for call in probes] == ["192.0.2.10"]
    assert [r.device.ip for r in results] == ["192.0.2.10"]


def test_every_local_address_is_skipped_not_only_the_default_one(probes, monkeypatch):
    monkeypatch.setattr(
        collectors, "find_local_addresses", lambda addresses: {"192.0.2.77"}
    )
    scan(["192.0.2.76", "192.0.2.77", "192.0.2.78", "198.51.100.5"], "198.51.100.5")
    assert [call["address"] for call in probes] == ["192.0.2.76", "192.0.2.78"]


def test_detect_host_skips_a_local_address():
    status = collectors.detect_host(
        "192.0.2.77", arp_table={}, local_addresses=frozenset({"192.0.2.77"})
    )
    assert (status.exists, status.reachable, status.packet_loss) == (False, False, 100)


def test_fallback_ping_keeps_the_source(monkeypatch):
    used = []

    def refuse(**kwargs):
        raise SocketPermissionError(True)

    def system_ping(**kwargs):
        used.append(kwargs)
        return PingResult(1.0, 0.0, 0.0)

    monkeypatch.setattr(collectors, "ping", refuse)
    monkeypatch.setattr(collectors, "system_ping", system_ping)
    monkeypatch.setattr(collectors, "ping_method", "icmplib")
    collectors.detect_host("192.0.2.10", "10.0.1.5", arp_table={})
    assert used[0]["source"] == "10.0.1.5"


@pytest.mark.parametrize(
    ("system", "flag"), [("Linux", "-I"), ("Darwin", "-S"), ("FreeBSD", "-S")]
)
def test_system_ping_passes_the_source_to_the_ping_command(monkeypatch, system, flag):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(ping_module.platform, "system", lambda: system)
    monkeypatch.setattr(ping_module.shutil, "which", lambda name: "/bin/ping")
    monkeypatch.setattr(ping_module.subprocess, "check_output", run)
    ping_module.system_ping("192.0.2.10", 1, 2, 1, source="10.0.1.5")
    ping_module.system_ping("192.0.2.10", 1, 2, 1)
    assert commands[0][:3] == ["ping", flag, "10.0.1.5"]
    assert commands[0][-1] == "192.0.2.10"
    assert "-I" not in commands[1] and "-S" not in commands[1]


# --- Monitor -----------------------------------------------------------------


def build(networks):
    with open("config.json") as file:
        config = json.load(file)
    return main.create_monitor(
        None,
        networks,
        config["database"],
        config["monitoring"]["arp_noise_limit"],
        0,
        0,
        config["monitoring"]["max_workers"],
        main.get_core_logger(),
        config["alert_rules"],
        "config.json",
        main.diagnostics,
    )


@pytest.fixture
def make_monitor(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    create_config_json("config.json")
    main.run_migrations("config.json")
    monkeypatch.setattr(main, "diagnostics", main.DiagnosticManager())
    monkeypatch.setattr(main, "monitor", None)
    return build


def run_cycles(monitor, cycles):
    """Run the real worker loop for a number of scan cycles."""
    remaining = [cycles]

    def wait(timeout=None):
        remaining[0] -= 1
        if remaining[0] <= 0:
            monitor._running = False

    monitor._running = True
    monitor._stop_event.wait = wait
    monitor.worker_loop()


def test_monitor_without_networks_scans_nothing(make_monitor):
    for networks in (None, []):
        monitor = make_monitor(networks)
        assert monitor.is_healthy()
        assert monitor.candidate_devices == {}
        assert monitor.networks == []


def test_monitor_with_a_plain_network_behaves_as_a_single_target_list(make_monitor):
    monitor = make_monitor([default_network("192.0.2.10-11")])
    assert monitor.is_healthy()
    assert set(monitor.candidate_devices) == {"192.0.2.10", "192.0.2.11"}
    assert monitor.target_sources == {}
    assert monitor.local_ip is None


def test_monitor_collects_targets_of_all_networks(make_monitor):
    monitor = make_monitor([default_network("192.0.2.50"), OFFICE])
    assert monitor.is_healthy()
    assert set(monitor.candidate_devices) == {
        "192.0.2.50",
        "192.0.2.10",
        "192.0.2.11",
        "192.0.2.12",
    }
    assert monitor.target_sources == {
        "192.0.2.10": "127.0.0.1",
        "192.0.2.11": "127.0.0.1",
        "192.0.2.12": "127.0.0.1",
    }


def test_monitor_accepts_the_targets_of_a_network_as_a_string(make_monitor):
    monitor = make_monitor([{"name": "lab", "targets": "192.0.2.1, 192.0.2.3"}])
    assert monitor.is_healthy()
    assert set(monitor.candidate_devices) == {"192.0.2.1", "192.0.2.3"}


def test_source_that_is_not_on_this_machine_is_reported(make_monitor):
    bad = {"name": "dmz", "targets": ["192.0.2.60"], "source": "192.0.2.250"}
    monitor = make_monitor([bad])
    assert not monitor.is_healthy()
    issue = main.diagnostics.issues["network_source"]
    assert issue["code"] == "NETWORK_SOURCE_UNAVAILABLE"
    assert "dmz" in issue["message"] and "192.0.2.250" in issue["message"]


def test_invalid_networks_are_reported(make_monitor):
    overlapping = [OFFICE, {"name": "lab", "targets": ["192.0.2.11"]}]
    monitor = make_monitor(overlapping)
    assert not monitor.is_healthy()
    assert main.diagnostics.issues["configuration"]["code"] == "INVALID_IP_ADDRESS"


def test_networks_are_scanned_at_their_own_interval(make_monitor, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(core_engine.time, "monotonic", lambda: clock[0])
    slow = {"name": "slow", "targets": ["192.0.2.20"], "interval": 30}
    monitor = make_monitor([slow, default_network("192.0.2.10")])

    def due():
        return sorted(monitor.select_due_candidates())

    assert due() == ["192.0.2.10", "192.0.2.20"]  # everything starts due
    clock[0] += 10
    assert due() == ["192.0.2.10"]  # interval 0: every cycle
    clock[0] += 19
    assert due() == ["192.0.2.10"]  # 29 seconds after the first scan
    clock[0] += 1
    assert due() == ["192.0.2.10", "192.0.2.20"]  # 30 seconds
    clock[0] += 1
    assert due() == ["192.0.2.10"]


def test_worker_loop_uses_sources_and_intervals(make_monitor, probes):
    slow = {"name": "slow", "targets": ["192.0.2.20"], "interval": 3600}
    lab = {"name": "lab", "targets": ["192.0.2.30"], "source": "127.0.0.1"}
    monitor = make_monitor([slow, lab, default_network("192.0.2.10")])
    run_cycles(monitor, 3)
    scanned = [call["address"] for call in probes]
    assert scanned.count("192.0.2.10") == 3
    assert scanned.count("192.0.2.30") == 3
    assert scanned.count("192.0.2.20") == 1  # not due again within an hour
    sources = {call["address"]: call["source"] for call in probes}
    assert sources == {
        "192.0.2.10": None,
        "192.0.2.20": None,
        "192.0.2.30": "127.0.0.1",
    }


def test_unscanned_network_does_not_trigger_a_device_move(make_monitor, probes):
    """A MAC seen in one network is not moved while its old address was not checked."""
    slow = {"name": "slow", "targets": ["192.0.2.20"], "interval": 3600}
    monitor = make_monitor([slow, default_network("192.0.2.10")])
    old = Device("192.0.2.20")
    old.mac, old.latency, old.packet_loss, old.jitter = "aa:aa:aa:aa:aa:aa", 1, 0, 0
    old.update_seen()
    monitor.storage.store_device(old)
    monitor._next_scan["slow"] = float("inf")  # not due in the next cycles
    collectors.read_arp_table = lambda: {"192.0.2.10": "aa:aa:aa:aa:aa:aa"}
    try:
        run_cycles(monitor, 2)
    finally:
        collectors.read_arp_table = dict
    assert "192.0.2.20" in {d.ip for d in monitor.get_device_history()}


def test_saving_networks_rebuilds_what_the_monitor_scans(make_monitor):
    monitor = make_monitor([default_network("192.0.2.50"), OFFICE])
    lab = {
        "name": "lab",
        "targets": ["192.0.2.60"],
        "source": "127.0.0.1",
        "interval": 10,
    }

    monitor.update_configuration(None, None, [default_network("192.0.2.51"), lab])

    assert set(monitor.candidate_devices) == {"192.0.2.51", "192.0.2.60"}
    assert [network.name for network in monitor.networks] == ["default", "lab"]
    assert monitor.target_sources == {"192.0.2.60": "127.0.0.1"}
    assert [n["name"] for n in monitor.load_config_json()["networks"]] == [
        "default",
        "lab",
    ]
    # Every network is due in the next cycle.
    assert sorted(monitor.select_due_candidates()) == ["192.0.2.51", "192.0.2.60"]


def test_saving_an_empty_list_stops_scanning(make_monitor):
    monitor = make_monitor([default_network("192.0.2.50")])
    monitor.update_configuration(None, None, [])
    assert monitor.candidate_devices == {}
    assert monitor.select_due_candidates() == {}
    assert monitor.load_config_json()["networks"] == []


def test_a_source_that_is_not_on_this_machine_cannot_be_saved(make_monitor):
    monitor = make_monitor([default_network("192.0.2.50")])
    before = Path("config.json").read_text()
    bad = {"name": "dmz", "targets": ["192.0.2.60"], "source": "192.0.2.250"}

    with pytest.raises(ValueError, match="192.0.2.250"):
        monitor.update_configuration(None, None, [bad])

    assert Path("config.json").read_text() == before
    assert set(monitor.candidate_devices) == {"192.0.2.50"}
    # The monitor keeps running, and the rejected value is not a health problem.
    assert monitor.is_healthy()
    assert "network_source" not in main.diagnostics.issues


def test_invalid_networks_cannot_be_saved(make_monitor):
    monitor = make_monitor([default_network("192.0.2.50")])
    before = Path("config.json").read_text()

    with pytest.raises(ValueError, match="192.0.2.50"):
        monitor.update_configuration(
            None,
            None,
            [default_network("192.0.2.50"), {"name": "b", "targets": ["192.0.2.50"]}],
        )

    assert Path("config.json").read_text() == before


# --- Configuration file and settings page ------------------------------------


def test_default_configuration_has_an_empty_default_network(tmp_path):
    path = tmp_path / "config.json"
    create_config_json(str(path))
    config = json.loads(path.read_text())
    assert config["networks"] == [{"name": "default", "targets": []}]
    assert "target_ip_list" not in config


def test_a_new_installation_is_healthy_and_scans_nothing(make_monitor):
    with open("config.json") as file:
        networks = json.load(file)["networks"]
    monitor = make_monitor(networks)
    assert monitor.is_healthy()
    assert monitor.candidate_devices == {}
    assert main.diagnostics.issues == {}


def write_config(tmp_path, networks):
    path = tmp_path / "config.json"
    create_config_json(str(path))
    config = json.loads(path.read_text())
    config["networks"] = networks
    path.write_text(json.dumps(config))
    return path


def test_settings_update_replaces_the_networks_and_keeps_other_settings(tmp_path):
    path = write_config(tmp_path, [OFFICE])
    before = json.loads(path.read_text())
    update_config_json(str(path), 8, None, [default_network("192.0.2.50")])
    saved = json.loads(path.read_text())
    assert saved["networks"] == [{"name": "default", "targets": ["192.0.2.50"]}]
    assert saved["monitoring"]["max_workers"] == 8
    assert saved["alert_rules"] == before["alert_rules"]
    assert saved["database"] == before["database"]


def test_settings_update_without_networks_keeps_them(tmp_path):
    path = write_config(tmp_path, [OFFICE])
    update_config_json(str(path), 8, None, None)
    assert json.loads(path.read_text())["networks"] == [OFFICE]


def test_settings_update_stores_the_source_and_interval(tmp_path):
    path = write_config(tmp_path, [])
    lab = {
        "name": "lab",
        "targets": ["192.0.2.60"],
        "source": "127.0.0.1",
        "interval": 45,
    }
    update_config_json(str(path), None, None, [lab])
    assert json.loads(path.read_text())["networks"] == [lab]


def test_settings_update_rejects_an_address_used_twice(tmp_path):
    path = write_config(tmp_path, [OFFICE])
    before = path.read_text()
    with pytest.raises(ValueError, match="192.0.2.11"):
        update_config_json(
            str(path), 8, None, [OFFICE, {"name": "lab", "targets": ["192.0.2.11"]}]
        )
    assert path.read_text() == before


def test_settings_update_rejects_networks_that_are_not_a_list(tmp_path):
    path = write_config(tmp_path, [])
    before = path.read_text()
    with pytest.raises(TypeError):
        update_config_json(str(path), None, None, OFFICE)
    assert path.read_text() == before


def test_dashboard_shows_a_placeholder_without_a_default_route(client, fake_monitor):
    fake_monitor.local_ip = None
    assert client.get("/api/stats").json()["identity"]["server_ip"] == "--"


# --- Debug logging -----------------------------------------------------------


@pytest.fixture
def debug_log(caplog):
    caplog.set_level(logging.DEBUG, logger="core")
    return caplog


def test_the_monitor_and_its_networks_are_described_in_the_debug_log(
    make_monitor, debug_log
):
    make_monitor([default_network("192.0.2.50"), {**OFFICE, "interval": 30}])
    assert "Creating the monitor: database=" in debug_log.text
    assert (
        "Network 'default': 1 targets, source=chosen by the system, interval=0s"
        in debug_log.text
    )
    assert (
        "Network 'office': 3 targets, source=127.0.0.1, interval=30s" in debug_log.text
    )


def test_names_in_the_log_cannot_break_a_line(make_monitor, debug_log):
    make_monitor([{"name": "a\nFAKE [ERROR] line", "targets": []}])
    assert "Network 'a\\nFAKE [ERROR] line'" in debug_log.text
    assert "\nFAKE" not in debug_log.text


def test_every_scan_cycle_is_summarized(make_monitor, probes, debug_log):
    monitor = make_monitor([default_network("192.0.2.10-11")])
    run_cycles(monitor, 1)
    assert "Scanning networks ['default']: 2 targets" in debug_log.text
    assert re.search(
        r"Scan cycle finished in \d+\.\d\ds: 2 of 2 addresses reachable",
        debug_log.text,
    )


def test_only_the_networks_that_are_due_are_logged(make_monitor, debug_log):
    slow = {"name": "slow", "targets": ["192.0.2.20"], "interval": 3600}
    monitor = make_monitor([slow, default_network("192.0.2.10")])
    monitor.select_due_candidates()
    debug_log.clear()
    monitor.select_due_candidates()
    assert "Scanning networks ['default']: 1 targets" in debug_log.text
    assert "slow" not in debug_log.text


def test_a_device_that_changes_reachability_is_logged(make_monitor, debug_log):
    monitor = make_monitor([default_network("192.0.2.10")])
    device = Device("192.0.2.10")
    device.reachable = True
    monitor.log_reachability_changes([device])
    assert "is now" not in debug_log.text  # a first scan is not a change

    device.reachable = False
    monitor.log_reachability_changes([device])
    monitor.log_reachability_changes([device])  # no change this time
    assert debug_log.text.count("Device 192.0.2.10 is now unreachable") == 1

    device.reachable = True
    monitor.log_reachability_changes([device])
    assert "Device 192.0.2.10 is now reachable" in debug_log.text


def test_saving_settings_is_logged_without_their_values(make_monitor, debug_log):
    monitor = make_monitor([default_network("192.0.2.10", "192.0.2.11")])
    monitor._reachability = {"192.0.2.10": True, "192.0.2.11": False}
    monitor.update_configuration(4, None, [default_network("192.0.2.10")])
    assert "Settings saved: max_workers, networks" in debug_log.text
    # Addresses that are no longer monitored are forgotten.
    assert monitor._reachability == {"192.0.2.10": True}


def test_retention_cleanup_reports_how_much_it_deleted(make_monitor, debug_log):
    monitor = make_monitor([])
    monitor.metric_retention_days = 30
    monitor.availability_retention_days = 90
    monitor._last_prune = None
    monitor.prune_availability_and_metrics()
    assert "Deleted 0 availability records older than 90 days" in debug_log.text
    assert "Deleted 0 metrics older than 30 days" in debug_log.text


def test_missing_icmp_privileges_are_logged_not_printed(
    make_monitor, monkeypatch, caplog, capsys
):
    monitor = make_monitor([])

    def refuse(**kwargs):
        raise SocketPermissionError(True)

    monkeypatch.setattr(core_engine, "ping", refuse)
    monitor.check_ping_preference()

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any("Privileged ICMP is unavailable" in r.getMessage() for r in warnings)
    assert "\n" not in warnings[-1].getMessage()
    assert capsys.readouterr().out == ""


def test_available_icmp_privileges_are_logged(make_monitor, monkeypatch, debug_log):
    monitor = make_monitor([])
    monkeypatch.setattr(core_engine, "ping", lambda **kwargs: None)
    monitor.check_ping_preference()
    assert "Privileged ICMP is available" in debug_log.text
    assert not [r for r in debug_log.records if r.levelno >= logging.WARNING]
