"""
Security regression tests. Each test describes the SECURE behaviour.
No network is scanned: target lists are empty and probes are stubbed.
"""

import io
import json
import logging
import os
from argparse import Namespace
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from woninet import main
from woninet.auth import store as store_module
from woninet.auth.passwords import hash_password, password_problem
from woninet.auth.store import AuthStore
from woninet.auth.throttle import LoginThrottle
from woninet.core import collectors
from woninet.core.models import Device, MetricRecord, PingResult
from woninet.database.tables import MetricTable
from woninet.server.app import app
from woninet.server.security import AuthSettings
from woninet.utilities import arguments
from woninet.utilities.create_configuration import create_config_json

PASSWORD = "violet-anchor-pebble-canyon"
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


@pytest.fixture
def auth(tmp_path, monkeypatch):
    accounts = AuthStore(tmp_path / "auth.db")
    accounts.set_password("admin", hash_password(PASSWORD))
    settings = AuthSettings(store=accounts)
    monkeypatch.setattr(app.state, "auth", settings, raising=False)
    app.state.login_throttle = LoginThrottle()  # a fresh history per test
    return settings


@pytest.fixture
def anonymous(monitor, auth):
    # No `with` block: the lifespan (and real scanning) is deliberately not started.
    return TestClient(app, base_url=URL, raise_server_exceptions=False)


@pytest.fixture
def client(monitor, auth):
    client = TestClient(app, base_url=URL, raise_server_exceptions=False)
    assert log_in(client).status_code == 303
    return client


def log_in(client, username="admin", password=PASSWORD, **kwargs):
    return client.post(
        "/login",
        data={"username": username, "password": password},
        follow_redirects=False,
        **kwargs,
    )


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
        "/api/health",
        "/docs",
        "/openapi.json",
        "/static/js/app.js",
    ],
)
def test_everything_requires_authentication(anonymous, path):
    assert anonymous.get(path).status_code == 401


@pytest.mark.parametrize("path", ["/", "/settings", "/docs", "/devices/192.0.2.10"])
def test_browser_is_sent_to_the_login_page(anonymous, path):
    response = anonymous.get(
        path, headers={"Accept": "text/html"}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


@pytest.mark.parametrize(
    "path",
    ["/login", "/static/css/login.css", "/static/img/favicon.ico"],
)
def test_login_page_needs_no_session(anonymous, path):
    assert anonymous.get(path).status_code == 200


def test_host_header_cannot_make_a_path_public(anonymous):
    response = anonymous.get("/api/devices", headers={"Host": "127.0.0.1/login?"})
    assert response.status_code in (400, 401)


def test_basic_authentication_is_no_longer_accepted(anonymous):
    response = anonymous.get("/api/devices", auth=("admin", PASSWORD))
    assert response.status_code == 401
    assert "www-authenticate" not in response.headers


def test_login_starts_a_session(anonymous):
    response = log_in(anonymous)
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert "secure" not in cookie
    assert anonymous.get("/api/devices").status_code == 200


def test_cookie_is_secure_over_tls(monitor, auth):
    client = TestClient(app, base_url="https://127.0.0.1:8080")
    cookie = log_in(client).headers["set-cookie"]
    assert cookie.startswith("__Host-woninet_session=")
    assert "; secure" in cookie.lower()
    assert client.get("/api/devices").status_code == 200


@pytest.mark.parametrize(
    "username, password",
    [("admin", "wrong-password-value"), ("nobody", PASSWORD)],
)
def test_wrong_credentials_are_refused_and_logged(
    anonymous, caplog, monkeypatch, username, password
):
    monkeypatch.setattr(logging.getLogger("core"), "propagate", True)
    response = log_in(anonymous, username, password)
    assert response.status_code == 401
    assert "set-cookie" not in response.headers
    assert "Failed login" in caplog.text
    assert password not in caplog.text


@pytest.mark.parametrize(
    "body", [b"", b"username=admin", b"password=x", b"x=" + b"a" * 5000]
)
def test_unusable_login_form_is_refused(anonymous, body):
    assert anonymous.post("/login", content=body).status_code == 400


def test_password_guessing_is_throttled(anonymous):
    for _ in range(10):
        assert log_in(anonymous, password="wrong").status_code == 401
    response = log_in(anonymous)
    assert response.status_code == 429
    assert int(response.headers["retry-after"]) > 0


def attempt(throttle, client, username="admin", known_browser=False):
    known_account = username.casefold() == "admin"
    return throttle.start_attempt(client, username, known_account, known_browser)


def test_account_is_slowed_down_across_addresses():
    throttle = LoginThrottle()
    for number in range(10):
        assert attempt(throttle, f"guesser-{number}") == 0
    assert attempt(throttle, "another-guesser", "ADMIN") > 0
    # A browser that has logged in before is not held up by the guessers.
    assert attempt(throttle, "browser:owner", known_browser=True) == 0


def test_made_up_names_cannot_reset_the_account_delay():
    throttle = LoginThrottle()
    for number in range(10):
        attempt(throttle, f"guesser-{number}")
    for number in range(2000):
        attempt(throttle, f"flood-{number}", f"made-up-{number}")
    assert attempt(throttle, "another-guesser") > 0


def test_owner_can_log_in_while_others_guess(anonymous, auth):
    assert log_in(anonymous).status_code == 303
    anonymous.cookies.delete("woninet_session")
    throttle = app.state.login_throttle
    for number in range(10):
        attempt(throttle, f"guesser-{number}")
    stranger = TestClient(app, base_url=URL)
    assert log_in(stranger).status_code == 429
    assert log_in(anonymous).status_code == 303


def test_new_password_forgets_known_browsers(auth):
    token = auth.store.add_known_browser(1)
    assert auth.store.known_browser_key(1, token)
    auth.store.set_password("admin", "replacement-hash")
    assert auth.store.known_browser_key(1, token) is None


def test_login_cannot_outlive_a_password_change(auth):
    old_hash = auth.store.get_credentials("admin")[1]
    auth.store.set_password("admin", "replacement-hash")
    auth.store.update_password_hash(1, old_hash, "stronger-hash-of-old-password")
    assert auth.store.get_credentials("admin")[1] == "replacement-hash"
    assert auth.store.create_session(1, old_hash) is None


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_foreign_file_owner_does_not_stop_startup(auth, monkeypatch):
    auth.store.path.chmod(0o644)

    def refuse(*args, **kwargs):
        raise PermissionError

    monkeypatch.setattr(type(auth.store.path), "chmod", refuse)
    assert AuthStore(auth.store.path).has_users()


@pytest.mark.parametrize(
    "option", ["--session-idle-minutes=4", "--session-max-hours=0"]
)
def test_too_short_session_times_are_refused(monkeypatch, option):
    monkeypatch.setattr("sys.argv", ["woninet", option])
    with pytest.raises(SystemExit):
        arguments.args()


def test_logout_ends_the_session(client):
    token = client.cookies["woninet_session"]
    response = client.post("/logout", follow_redirects=False)
    assert response.headers["location"] == "/login"
    # The server forgot the session, so a copied cookie is useless too.
    client.cookies.set("woninet_session", token)
    assert client.get("/api/devices").status_code == 401


def test_new_password_ends_all_sessions(client, auth):
    auth.store.set_password("admin", hash_password("another-long-passphrase"))
    assert client.get("/api/devices").status_code == 401


@pytest.fixture
def clock(monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(store_module.time, "time", lambda: now[0])
    return now


def test_polling_does_not_keep_a_session_alive(clock, client):
    for _ in range(3):
        clock[0] += 9 * 60
        assert client.get("/api/devices").status_code == 200
    clock[0] += 4 * 60  # 31 minutes without user activity
    assert client.get("/api/devices").status_code == 401


def test_user_activity_keeps_a_session_alive_until_its_maximum(clock, client):
    start = clock[0]
    while clock[0] + 20 * 60 < start + 12 * 3600:
        clock[0] += 20 * 60
        assert client.post("/api/auth/activity").status_code == 204
    clock[0] = start + 12 * 3600
    assert client.get("/api/devices").status_code == 401


def test_session_tokens_are_not_stored(client, auth):
    assert (
        client.cookies["woninet_session"].encode() not in auth.store.path.read_bytes()
    )


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_only_the_owner_can_read_the_account_database(auth):
    assert auth.store.path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    "password",
    [
        "fourteen-chars",
        "a" * 20,
        "abcabcabcabcabcabc",
        "PasswordPassword",
        "woninet-admin-2026",
        "x1" * 70,
    ],
)
def test_weak_passwords_are_rejected(password):
    assert password_problem(password, "admin")


def test_long_passphrase_is_accepted():
    assert password_problem(PASSWORD, "admin") is None


def set_password_arguments(tmp_path):
    return Namespace(config=str(tmp_path / "config.json"), auth_db=None)


def test_password_can_be_set_from_a_pipe(tmp_path, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))
    main.set_admin_password(set_password_arguments(tmp_path), logging.getLogger("test"))
    user, password_hash = AuthStore(tmp_path / "auth.db").get_credentials("admin")
    assert user.username == "admin"
    assert password_hash.startswith("$argon2id$")


def test_rejected_password_creates_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    with pytest.raises(SystemExit):
        main.set_admin_password(
            set_password_arguments(tmp_path), logging.getLogger("test")
        )
    assert not (tmp_path / "auth.db").exists()


def server_arguments(tmp_path, host="127.0.0.1", tls=False):
    return Namespace(
        host=host,
        ssl_certfile="c" if tls else None,
        ssl_keyfile="k" if tls else None,
        config=str(tmp_path / "config.json"),
        auth_db=None,
        session_idle_minutes=30,
        session_max_hours=12,
    )


def test_server_needs_an_account(tmp_path):
    arguments = server_arguments(tmp_path)
    with pytest.raises(SystemExit):
        main.check_server_settings(arguments, logging.getLogger("test"))
    AuthStore(tmp_path / "auth.db").set_password("admin", "hash")
    settings = main.check_server_settings(arguments, logging.getLogger("test"))
    assert (settings.idle_seconds, settings.max_seconds) == (1800, 43200)


def test_listening_beyond_localhost_needs_tls(tmp_path):
    AuthStore(tmp_path / "auth.db").set_password("admin", "hash")
    with pytest.raises(SystemExit):
        main.check_server_settings(
            server_arguments(tmp_path, host="0.0.0.0"), logging.getLogger("test")
        )


# --- Browser attacks ---------------------------------------------------------


def test_unknown_host_header_is_rejected(client):
    response = client.get("/api/devices", headers={"Host": "attacker.example"})
    assert response.status_code == 400


def test_cross_origin_login_is_rejected(anonymous):
    assert log_in(anonymous, headers=EVIL).status_code == 403


def test_cross_origin_logout_is_rejected(client):
    assert client.post("/logout", headers=EVIL).status_code == 403
    assert client.get("/api/devices").status_code == 200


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
    with monitor.storage.session_factory() as session:
        assert session.query(MetricTable).count() == 1
