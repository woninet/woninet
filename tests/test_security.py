"""
Security regression tests. Each test describes the SECURE behaviour.
No network is scanned: target lists are empty and probes are stubbed.
"""

import json
import logging
from argparse import Namespace
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from woninet import main
from woninet.core import collectors
from woninet.core.models import Device, MetricRecord, PingResult
from woninet.server.app import app
from woninet.server.security import LoginThrottle
from woninet.utilities.create_configuration import create_config_json

PASSWORD = "correct-horse-battery"
EVIL = {"Origin": "http://evil.example"}
URL = "http://127.0.0.1:8080"


def build_monitor():
    config = saved_config()
    return main.create_monitor(
        "127.0.0.1",
        [],
        config["database"],
        config["monitoring"]["arp_noise_limit"],
        config["database"]["metric_retention_days"],
        config["database"]["availability_retention_days"],
        config["monitoring"]["max_workers"],
        main.get_core_logger(),
        config["alert_rules"],
        "config.json",
        main.diagnostics,
    )


def networks_field(targets: list[str]) -> str:
    return json.dumps([{"name": "lab", "targets": targets}])


def saved_config():
    with open("config.json") as file:
        return json.load(file)


@pytest.fixture
def monitor(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    create_config_json("config.json")
    main.run_migrations("config.json")
    monkeypatch.setattr(main, "diagnostics", main.DiagnosticManager())
    monkeypatch.setattr(main, "monitor", None)
    return build_monitor()


@pytest.fixture(autouse=True)
def security_state(monkeypatch):
    monkeypatch.setattr(app.state, "dashboard_password", PASSWORD, raising=False)
    throttle = getattr(app.state, "login_throttle", None)

    if throttle is None:
        app.state.login_throttle = LoginThrottle()
    else:
        monkeypatch.setattr(app.state, "login_throttle", type(throttle)())


@pytest.fixture
def anonymous(monitor):
    # No `with` block: the lifespan (and real scanning) is deliberately not started.
    return TestClient(app, base_url=URL, raise_server_exceptions=False)


@pytest.fixture
def client(monitor):
    client = TestClient(app, base_url=URL, raise_server_exceptions=False)
    client.auth = ("admin", PASSWORD)
    return client


def known_device(monitor, ip="192.0.2.10", mac="aa:aa:aa:aa:aa:aa"):
    device = Device(ip)
    device.mac, device.latency, device.packet_loss, device.jitter = mac, 1.0, 0.0, 0.0
    monitor.storage.store_device(device)
    return device


# --- Access control ----------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/api/devices",
        "/api/settings",
        "/api/stats",
        "/api/health",
        "/docs",
        "/openapi.json",
        "/static/js/app.js",
    ],
)
def test_everything_requires_authentication(anonymous, path):
    assert anonymous.get(path).status_code == 401


def test_correct_password_is_accepted(client):
    assert client.get("/api/stats").status_code == 200


def test_password_guessing_is_throttled(anonymous):
    for _ in range(10):
        assert anonymous.get("/api/stats", auth=("admin", "wrong")).status_code == 401
    assert anonymous.get("/api/stats", auth=("admin", "wrong")).status_code == 429


@pytest.mark.parametrize(
    "host, password, tls",
    [("127.0.0.1", "short", False), ("0.0.0.0", PASSWORD, False)],
)
def test_unsafe_server_settings_are_refused(tmp_path, monkeypatch, host, password, tls):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WONINET_PASSWORD", password)
    arguments = Namespace(
        host=host, ssl_certfile="c" if tls else None, ssl_keyfile="k" if tls else None
    )
    with pytest.raises(SystemExit):
        main.check_server_settings(arguments, logging.getLogger("test"))


# --- Browser attacks ---------------------------------------------------------


def test_unknown_host_header_is_rejected(client):
    response = client.get("/api/stats", headers={"Host": "attacker.example"})
    assert response.status_code == 400


def test_cross_origin_change_is_rejected(client):
    response = client.post("/api/settings", data={"max_workers": "8"}, headers=EVIL)
    assert response.status_code == 403
    assert saved_config()["monitoring"]["max_workers"] == 4


def test_same_origin_change_is_accepted(client):
    response = client.post(
        "/api/settings", data={"max_workers": "8"}, headers={"Origin": URL}
    )
    assert response.status_code == 201


def test_restart_is_not_a_get_request(client):
    assert client.get("/api/health/restart").status_code == 405


def test_security_headers_are_sent(client):
    headers = client.get("/").headers
    assert "script-src 'self';" in headers["content-security-policy"]
    assert headers["x-frame-options"] == "DENY"
    assert headers["x-content-type-options"] == "nosniff"


# --- Input validation --------------------------------------------------------


@pytest.mark.parametrize(
    "form",
    [
        {"max_workers": "0"},
        {"max_workers": "100000"},
        {"arp_noise_limit": "-1"},
        {"arp_noise_limit": "nan"},
        {"networks": networks_field(["bogus"])},
        {"networks": networks_field(["10.0.0.0-300000"])},
        {"networks": networks_field(["fe80::1%<img src=y onerror=alert(1.0)>"])},
        {"networks": networks_field([f"10.0.{i}.0-255" for i in range(5)])},
        {"networks": "not json"},
    ],
)
def test_bad_settings_are_rejected_and_not_saved(client, form):
    before = saved_config()
    assert client.post("/api/settings", data=form).status_code == 422
    assert saved_config() == before


def test_partial_update_keeps_networks_and_an_empty_list_clears_them(client, monitor):
    lab = [{"name": "lab", "targets": ["192.0.2.10"]}]
    monitor.update_configuration(None, None, lab)
    client.post("/api/settings", data={"max_workers": "4"})
    assert saved_config()["networks"] == lab
    client.post("/api/settings", data={"networks": "[]"})
    assert saved_config()["networks"] == []


def test_bad_configuration_can_be_repaired(client, monkeypatch):
    config = saved_config()
    config["monitoring"]["max_workers"] = 0
    with open("config.json", "w") as file:
        json.dump(config, file)
    monkeypatch.setattr(main, "monitor", None)
    monkeypatch.setattr(main, "config_json_path", "config.json")
    monkeypatch.setattr(main, "logger", main.get_core_logger())
    monkeypatch.setattr(main, "detect_local_ip", lambda logger: "127.0.0.1")
    manager = main.MonitorManager()
    monkeypatch.setattr(app.state, "monitor_manager", manager, raising=False)
    manager.start()
    try:
        assert not main.monitor.is_healthy()
        response = client.post("/api/settings", data={"max_workers": "4"})
        assert response.status_code == 201
        assert main.monitor.is_healthy()
    finally:
        manager.stop()


# --- Detection integrity -----------------------------------------------------


@pytest.mark.parametrize("mac", ["aa:aa:aa:aa:aa:aa", None])  # local and routed
def test_host_going_down_raises_an_alert(monitor, monkeypatch, mac):
    device = known_device(monitor, mac=mac)
    monitor.candidate_devices = {device.ip: Device(device.ip)}
    monkeypatch.setattr(collectors, "read_arp_table", dict)
    monkeypatch.setattr(collectors, "ping_method", "icmplib")
    monkeypatch.setattr(collectors, "ping", lambda **_: PingResult(0, 1.0, 0.0))
    for _ in range(10):
        for result in collectors.PingCollector().collect(
            monitor.candidate_devices, "127.0.0.1", monitor.get_device_history()
        ):
            metrics = [result.latency, result.packet_loss, result.jitter]
            monitor.submit_to_history(result.device, metrics)
            if result.device is not None:
                monitor.alert_engine.evaluate(
                    result.device.ip, metrics, monitor.consecutive_checks
                )
        monitor.clean_up_database()
    events = monitor.classify_recent_alert_events()
    assert [(e["metric"], e["event_type"]) for e in events] == [
        ("packet_loss", "trigger")
    ]


def test_fallback_packet_loss_is_a_percentage(monkeypatch):
    monkeypatch.setattr(collectors, "ping_method", "system_ping")
    monkeypatch.setattr(
        collectors, "system_ping", lambda **_: PingResult(5.0, 50.0, 0.0)
    )
    status = collectors.detect_host(
        "192.0.2.10", "127.0.0.1", arp_table={}, arp_noise_limit=0
    )
    assert status.packet_loss == 50.0


def test_old_metrics_are_pruned(monitor):
    # Set metric_retention_days to 30, overriding the default configuration.
    monitor.update_configuration(None, None, None, 30, None)
    for age in (31, 1):
        monitor.storage.store_metric(
            MetricRecord(
                "192.0.2.10", "latency", 1.0, datetime.now() - timedelta(days=age)
            )
        )
    monitor.prune_availability_and_metrics()
    assert monitor.count_resources()[1] == 1
