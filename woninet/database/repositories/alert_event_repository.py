from typing import Literal

from sqlalchemy.orm import Session

from woninet.database.tables import AlertEventTable


class AlertEventRepository:
    """
    Repository for persisting Alert Event entries.

    Encapsulate ORM operations on `AlertEventTable`.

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
        self.session = session

    def insert(self, event: AlertEventTable) -> None:
        """
        Insert new alert event in the database.

        Args:
            event (AlertEvent): Instance of the AlertEventTable class.
        """
        self.session.add(event)

    def fetch_recent_alert_events(
        self,
        limit: int = 10,
        offset: int = 0,
        ip: str | None = None,
        event_type: Literal["trigger", "recover"] | None = None,
    ) -> list[AlertEventTable]:
        """
        Return the last 10 alert events of all devices.

        Args:
            limit (int): Apply a limit to search.
            offset (int): Apply an offset to search.
            ip (str): Filter events by device IP address. If None, include all devices.
            event_type (Literal["trigger", "recover"]): Filter events by type.
                If None, include all event types.

        Returns: List of found events, or an empty list if found none
        """
        query = self.session.query(AlertEventTable)
        if ip is not None:
            query = query.filter_by(device_ip=ip)
        if event_type is not None:
            query = query.filter_by(event_type=event_type)
        return (
            query.order_by(AlertEventTable.id.desc()).offset(offset).limit(limit).all()
        )

    def fetch_recent_device_alert_events(
        self, ip: str, limit: int = 10
    ) -> list[AlertEventTable]:
        """
        Returns the last 10 alert events of a device for a given IP address.

        Args:
            ip (str): IP address to search for.
            limit (int): Apply a limit to search.

        Returns:
            list[AlertEventTable]: List of found event, or an empty list if found none.
        """
        return (
            self.session.query(AlertEventTable)
            .filter_by(device_ip=ip)
            .order_by(AlertEventTable.id.desc())
            .limit(limit)
            .all()
        )

    def count_alert_events(
        self, ip: str, event_type: Literal["trigger", "recover"]
    ) -> int:
        """
        Return a count of rows in the AlertEventTable.

        Args:
            ip (str): Filter events by device IP address. If None, include all devices.
            event_type (Literal["trigger", "recover"]): Filter events by type.
                If None, include all event types.
        """
        query = self.session.query(AlertEventTable)
        if ip is not None:
            query = query.filter_by(device_ip=ip)
        if event_type is not None:
            query = query.filter_by(event_type=event_type)

        return query.count()
