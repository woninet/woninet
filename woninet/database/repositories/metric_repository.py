from datetime import datetime

from sqlalchemy.orm import Session

from woninet.core.models import MetricRecord
from woninet.database.tables import MetricTable


class MetricRepository:
    """
    Repository for persisting and retrieving MetricRecord entities.

    Encapsulate OEM operations on `MetricTable` and expose a
    simple API in terms of the domain model `MetricRecord`.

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

    def insert(self, metric: MetricRecord) -> None:
        """
        Insert new metric in the database.

        Args:
            metric (MetricRecord): An object of domain `MetricRecord` instance.
        """
        self.session.add(
            MetricTable(
                device_ip=metric.device_ip,
                metric=metric.metric,
                value=metric.value,
                timestamp=metric.timestamp or datetime.now(),
            )
        )

    def delete_older_than(self, cutoff: datetime) -> int:
        """
        Delete metrics recorded before the cutoff.

        Args:
            cutoff (datetime): Records before this datetime are deleted.
        """
        return (
            self.session.query(MetricTable)
            .filter(MetricTable.timestamp < cutoff)
            .delete(synchronize_session=False)
        )
