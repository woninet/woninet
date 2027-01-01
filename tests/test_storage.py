from woninet.core.models import Device, MetricRecord
from woninet.core.storage import StorageEngine
from woninet.database.tables import MetricTable


def test_storage_engine_persists_device(db_session):
    storage = StorageEngine(session_factory=lambda: db_session)
    device = Device(ip="192.168.1.10")

    storage.store_device(device)
    result = storage.fetch_device_info("192.168.1.10")

    assert result is not None
    assert result.ip == "192.168.1.10"


def test_storage_engine_persists_metric(db_session):
    storage = StorageEngine(session_factory=lambda: db_session)
    metric = MetricRecord(device_ip="192.168.1.10", metric="latency", value="20")

    storage.store_metric(metric)
    result = db_session.query(MetricTable).all()

    assert len(result) == 1
    assert result[0].device_ip == "192.168.1.10"
