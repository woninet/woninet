"""
Tests for networks (source address and interval per group of targets) and for
skipping this machine's own addresses. No packet is sent: probes are stubbed.
"""

import json
import subprocess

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
from woninet.utilities.validation import MAX_TARGETS, validate_networks

OFFICE = {"name": "office", "targets": ["192.0.2.10-12"], "source": "127.0.0.1"}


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


def test_target_ip_list_becomes_the_default_network():
    default, office = validate_networks([OFFICE], ["192.0.2.50"])
    assert (default.name, default.targets, default.source) == (
        "default",
        ("192.0.2.50",),
        None,
    )
    assert office.name == "office"


def test_empty_target_ip_list_creates_no_network():
    assert validate_networks(None, []) == []
    assert validate_networks(None, None) == []


@pytest.mark.parametrize(
    "networks",
    [
        "office",
        ["office"],
        [{"targets": ["192.0.2.1"]}],  # no name
        [{"name": " ", "targets": ["192.0.2.1"]}],
        [{"name": "a" * 65, "targets": ["192.0.2.1"]}],
        [{"name": "lab"}],  # no targets
        [{"name": "lab", "targets": []}],
        [{"name": "lab", "targets": "192.0.2.1"}],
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


def test_address_cannot_be_in_target_ip_list_and_a_network():
    with pytest.raises(ValueError, match="192.0.2.11"):
        validate_networks([OFFICE], ["192.0.2.11"])


def test_name_default_is_taken_by_the_target_ip_list():
    with pytest.raises(ValueError, match="used twice"):
        validate_networks([{"name": "default", "targets": ["192.0.2.1"]}], ["10.0.0.1"])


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


def build(networks, targets=()):
    with open("config.json") as file:
        config = json.load(file)
    return main.create_monitor(
        None,
        list(targets),
        config["database"],
        config["monitoring"]["arp_noise_limit"],
        0,
        0,
        config["monitoring"]["max_workers"],
        main.get_core_logger(),
        config["alert_rules"],
        "config.json",
        main.diagnostics,
        networks,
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


def test_monitor_without_networks_behaves_as_before(make_monitor):
    monitor = make_monitor(None, ["192.0.2.10-11"])
    assert monitor.is_healthy()
    assert set(monitor.candidate_devices) == {"192.0.2.10", "192.0.2.11"}
    assert monitor.target_sources == {}
    assert monitor.local_ip is None


def test_monitor_collects_targets_of_all_networks(make_monitor):
    monitor = make_monitor([OFFICE], ["192.0.2.50"])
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
    monitor = make_monitor([slow], ["192.0.2.10"])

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
    monitor = make_monitor([slow, lab], ["192.0.2.10"])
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
    monitor = make_monitor([slow], ["192.0.2.10"])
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


def test_changing_target_ip_list_rebuilds_the_networks(make_monitor):
    monitor = make_monitor([OFFICE], ["192.0.2.50"])
    monitor.update_configuration(None, None, ["192.0.2.51"])
    assert set(monitor.candidate_devices) == {
        "192.0.2.51",
        "192.0.2.10",
        "192.0.2.11",
        "192.0.2.12",
    }
    assert [network.name for network in monitor.networks] == ["default", "office"]


# --- Configuration file and settings page ------------------------------------


def test_default_configuration_has_no_networks(tmp_path):
    path = tmp_path / "config.json"
    create_config_json(str(path))
    assert json.loads(path.read_text())["networks"] == []


def test_settings_update_keeps_the_networks(tmp_path):
    path = tmp_path / "config.json"
    create_config_json(str(path))
    config = json.loads(path.read_text())
    config["networks"] = [OFFICE]
    path.write_text(json.dumps(config))
    update_config_json(str(path), None, None, ["192.0.2.50"])
    saved = json.loads(path.read_text())
    assert saved["networks"] == [OFFICE]
    assert saved["target_ip_list"] == ["192.0.2.50"]


def test_settings_update_rejects_an_address_used_by_a_network(tmp_path):
    path = tmp_path / "config.json"
    create_config_json(str(path))
    config = json.loads(path.read_text())
    config["networks"] = [OFFICE]
    path.write_text(json.dumps(config))
    before = path.read_text()
    with pytest.raises(ValueError, match="192.0.2.11"):
        update_config_json(str(path), None, None, ["192.0.2.11"])
    assert path.read_text() == before


def test_settings_page_reports_an_address_used_by_a_network(client, fake_monitor):
    fake_monitor.config["networks"] = [OFFICE]
    response = client.post("/api/settings", data={"target_ip_list": "192.0.2.11"})
    assert response.status_code == 422
    assert "192.0.2.11" in response.json()["detail"]
    assert fake_monitor.config_updates == []


def test_dashboard_shows_a_placeholder_without_a_default_route(client, fake_monitor):
    fake_monitor.local_ip = None
    assert client.get("/api/stats").json()["identity"]["server_ip"] == "--"
