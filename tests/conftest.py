import copy
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from woninet.auth.passwords import hash_password
from woninet.auth.store import AuthStore
from woninet.auth.throttle import LoginThrottle
from woninet.core.diagnostic import DiagnosticManager
from woninet.database.engine import DatabaseEngine
from woninet.database.tables import DeviceTable
from woninet.server.app import app
from woninet.server.dependencies import require_configurable_monitor, require_monitor
from woninet.server.security import AuthSettings

_start_uptime = datetime.now()
TEST_PASSWORD = "test-password-123"

TEST_DEVICES = [
    DeviceTable(ip="192.168.1.10", latency=32, packet_loss=0),
    DeviceTable(ip="192.168.100.1", latency=12, packet_loss=0),
    DeviceTable(ip="192.168.100.2", latency=8, packet_loss=0),
]

TEST_ALERT_EVENTS = [
    {
        "event_type": "trigger",
        "device_ip": "192.168.1.10",
        "metric": "latency",
        "value": 150.5,
        "timestamp": "2026-10-19T10:15:00",
    },
    {
        "event_type": "recover",
        "device_ip": "192.168.1.10",
        "metric": "latency",
        "value": 30.0,
        "timestamp": "2026-10-19T10:20:00",
    },
    {
        "event_type": "trigger",
        "device_ip": "192.168.100.1",
        "metric": "packet_loss",
        "value": 5.0,
        "timestamp": "2026-10-19T10:25:00",
    },
]

TEST_CONFIG = {
    "monitoring": {
        "max_workers": 16,
        "arp_noise_limit": 50,
    },
    "networks": [
        {"name": "default", "targets": ["192.168.1.1-100", "192.168.1.110"]},
    ],
    "database": {"metric_retention_days": 30, "availability_retention_days": 90},
}

diagnostics = DiagnosticManager()


@pytest.fixture
def db_session():
    db_engine = DatabaseEngine(
        database_type="sqlite", database_path=":memory:", diagnostics=diagnostics
    )
    db_engine.init_db()

    session_factory = db_engine.get_session_factory()
    session = session_factory()

    try:
        yield session
    finally:
        session.close()


class FakeStorage:
    def __init__(self):
        self.calls = []

    def record_availability(self, checks, hour_start, database_type):
        self.calls.append((checks, hour_start))


class FakeMonitor:
    def __init__(
        self,
        devices: list[DeviceTable] = TEST_DEVICES,
        storage: FakeStorage | None = None,
    ):
        self.storage = storage if storage is not None else FakeStorage()
        self.devices = devices if devices is not None else list(TEST_DEVICES)
        self.candidate_devices = self.devices
        self.local_ip = "192.168.200.100"
        self.default_gateway = "192.168.200.1"
        self.config: dict = copy.deepcopy(TEST_CONFIG)
        self.database_type: str = "sqlite"
        self.config_updates: list[dict] = []
        self.update_error: Exception | None = None
        self.alert_events: list[dict] = list(TEST_ALERT_EVENTS)
        self.availability_calls: list[tuple[int, str]] = []
        self.alert_query_calls: list[dict] = []

    def load_config_json(self):
        return dict(self.config)

    def update_configuration(self, **kwargs):
        if self.update_error is not None:
            raise self.update_error
        self.config_updates.append(kwargs)
        for k, v in kwargs.items():
            if v is not None:
                if k == "networks":
                    self.config.update({k: v})
                else:
                    self.config["monitoring"].update({k: v})

    def get_alert_events(self):
        return self.alert_events

    def get_device_history(self):
        return self.devices

    def device_exists(self, ip: str) -> bool:
        ip_list = [d.ip for d in self.devices]
        return ip in ip_list

    def get_device_info(self, ip: str):
        device = next((d for d in self.devices if d.ip == ip), None)
        return (
            device,
            {"latency": "ok", "packet_loss": "ok"},
            [],
        )

    def count_resources(self):
        return (len(self.devices), 0)

    def is_healthy(self):
        return True

    def is_alive(self):
        return True

    def database_health(self):
        return {"connection": "ok", "schema": "ok"}

    def uptime(self):
        return (datetime.now() - _start_uptime).seconds

    def _filtered_alert_events(self, ip: str | None, event_type: str | None):
        return [
            e
            for e in self.alert_events
            if (ip is None or ip in e["device_ip"])
            and (event_type is None or e["event_type"] == event_type)
        ]

    def classify_recent_alert_events(
        self,
        limit: int = 10,
        offset: int = 0,
        ip: str | None = None,
        event_type: str | None = None,
    ):
        self.alert_query_calls.append(
            {"limit": limit, "offset": offset, "ip": ip, "event_type": event_type}
        )
        return self._filtered_alert_events(ip, event_type)

    def count_alert_events(self, ip: str | None = None, event_type: str | None = None):
        return len(self._filtered_alert_events(ip, event_type))

    def get_availability(
        self,
        ip: str,
        days: int = 90,
        granularity: str = "day",
        database_type: str = "sqlite",
    ):
        self.availability_calls.append((ip, days, granularity))
        return {
            "ip": ip,
            "granularity": granularity,
            "buckets": [],
            "summary": {"uptime": None, "checks": 0},
        }


@pytest.fixture
def fake_storage():
    return FakeStorage()


@pytest.fixture
def fake_monitor(fake_storage):
    return FakeMonitor(storage=fake_storage)


@pytest.fixture
def auth(tmp_path, monkeypatch):
    """An account database with the admin account, installed on the app."""
    store = AuthStore(tmp_path / "auth.db")
    store.set_password("admin", hash_password(TEST_PASSWORD))
    settings = AuthSettings(store=store)
    monkeypatch.setattr(app.state, "auth", settings, raising=False)
    app.state.login_throttle = LoginThrottle()  # a fresh history per test
    return settings


@pytest.fixture
def client(auth, fake_monitor):
    app.dependency_overrides[require_monitor] = lambda: fake_monitor
    app.dependency_overrides[require_configurable_monitor] = lambda: fake_monitor
    try:
        client = TestClient(app, base_url="http://127.0.0.1:8080")
        client.cookies.set(
            "woninet_session",
            auth.store.create_session(1, auth.store.get_credentials("admin")[1]),
        )
        yield client
    finally:
        app.dependency_overrides.clear()
