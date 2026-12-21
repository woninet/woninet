from datetime import datetime
from logging import getLogger

from sqlalchemy.orm import Session

from woninet.core.models import Device
from woninet.database.tables import DeviceTable

core_logger = getLogger("core")


class DeviceRepository:
    """
    Repository for persisting and retrieving Device entities.

    Encapsulate ORM operations on `DeviceTable` and expose a
    simple API in terms of the domain model `Device`.

    Attributes:
        session (Session): SQLAlchemy session used for
            database operations
    """

    def __init__(self, session: Session) -> None:
        """
        Initialize the repository.

        Args:
            session (Session): SQLAlchemy session used for all database operations.
        """
        self.session: Session = session

    def upsert(self, dev: Device) -> None:
        """
        Insert or update a device into the database.

        The record is looked up by IP address only. Address changes are handled
        by `move_many()` after a complete scan. If the record is found, its MAC
        and metric fields are updated. The `last_seen` timestamp is set to
        `dev.last_seen` or the current time, and is only updated when device is
        reachable (`dev.latency > 0`).

        All changes are committed immediately.

        Args:
            dev (Device): Domain `Device` instance.
        """
        existing = (
            self.session.query(DeviceTable).filter(DeviceTable.ip == dev.ip).first()
        )
        now = datetime.now()

        if dev.mac and (existing is None or existing.mac != dev.mac):
            self._report_identity_change(dev, existing)

        if existing:
            if dev.mac:
                existing.mac = dev.mac
            existing.latency = dev.latency
            if dev.latency > 0:
                existing.last_seen = dev.last_seen or now
            existing.packet_loss = dev.packet_loss
            existing.jitter = dev.jitter
        else:
            existing = DeviceTable(
                ip=dev.ip,
                mac=dev.mac,
                latency=dev.latency,
                packet_loss=dev.packet_loss,
                jitter=dev.jitter,
                last_seen=dev.last_seen or now,
            )
            self.session.add(existing)

    def move_many(self, moves: list[tuple[str, str]]) -> list[tuple[str, str]]:
        """
        Move device records to their new addresses, all at once.

        Each record at an old address keeps its identity, takes the latest state
        stored for its new address, and replaces the record there. Moving the
        records together also handles devices that swapped addresses.

        Args:
            moves (list[tuple[str, str]]): `(old_ip, new_ip)` pairs. Every old
                address and every new address must appear only once.

        Returns:
            list[tuple[str, str]]: The moves for which both records existed.
        """
        addresses = {ip for pair in moves for ip in pair}
        query = self.session.query(DeviceTable).filter(DeviceTable.ip.in_(addresses))
        rows = {row.ip: row for row in query}
        moves = [(old, new) for old, new in moves if old in rows and new in rows]

        # Read the new state before any record is changed.
        fields = ("mac", "latency", "packet_loss", "jitter", "last_seen")
        latest = {
            new: {field: getattr(rows[new], field) for field in fields}
            for _, new in moves
        }
        sources = {old for old, _ in moves}
        for _, new in moves:
            if new not in sources:
                self.session.delete(rows[new])
        for old, _ in moves:
            rows[old].ip = f"moving:{rows[old].id}"  # temporary, always unique
        self.session.flush()  # free every address before it is reused

        for old, new in moves:
            rows[old].ip = new
            for field, value in latest[new].items():
                setattr(rows[old], field, value)
        return moves

    def _report_identity_change(
        self, dev: Device, existing: DeviceTable | None
    ) -> None:
        """
        Log MAC changes and MACs shared between addresses (possible spoofing).
        """
        if existing is not None and existing.mac:
            core_logger.security(
                f"MAC of {dev.ip} changed from {existing.mac} to {dev.mac}"
            )
        other = (
            self.session.query(DeviceTable)
            .filter(DeviceTable.mac == dev.mac, DeviceTable.ip != dev.ip)
            .first()
        )
        if other is not None:
            core_logger.security(
                f"MAC {dev.mac} on {dev.ip} is also recorded for {other.ip}"
            )

    def delete(self, device: Device) -> None:
        """
        Delete a device from the database by its IP address.

        Looks up the stored record matching `device.ip` and removes it from the
        session if found.

        Args:
            device (Device): Domain `Device` instance whose database record should
                be removed.
        """
        existing = (
            self.session.query(DeviceTable).filter(DeviceTable.ip == device.ip).first()
        )

        if existing:
            self.session.delete(existing)

    def fetch_devices(self) -> list[Device]:
        """
        Return all existing devices from the database.

        Returns:
            list[Device]: A list of `Device` instances from `DeviceTable` in the database.
        """
        rows = self.session.query(DeviceTable).all()
        result = []
        for row in rows:
            dev = Device(ip=row.ip)
            dev.mac = row.mac
            dev.latency = row.latency
            dev.packet_loss = row.packet_loss
            dev.jitter = row.jitter
            dev.last_seen = row.last_seen
            result.append(dev)
        return result

    def fetch_device(self, ip: str) -> Device | None:
        """
        Return a device from the database for the given IP address or
        `None` if not found.
        """
        row = self.session.query(DeviceTable).filter_by(ip=ip).one_or_none()
        if row is not None:
            device = Device(ip=row.ip)
            device.mac = row.mac
            device.latency = row.latency
            device.last_seen = row.last_seen
            device.packet_loss = row.packet_loss
            device.jitter = row.jitter
            return device
        return None

    def count_devices(self) -> int:
        """
        Return the number of existing devices in the database.

        Returns:
            int: Number of devices in the database.
        """
        total = self.session.query(DeviceTable).count()
        return total

    def mark_offline_devices(self, last_seen: datetime):
        """
        Mark devices that have not been seen since `last_seen` as offline by
        setting their latency and jitter to zero and packet loss to 100.

        Args:
            last_seen (datetime): Cutoff time for identifying offline devices.
        """
        devices = self.session.query(DeviceTable).all()
        for device in devices:
            if device.last_seen < last_seen:
                device.latency = 0.0
                device.jitter = 0.0
                device.packet_loss = 100.0
