import json
import logging
import threading
import time
from datetime import date, datetime, timedelta
from datetime import time as dt_time
from typing import Any, Literal

from icmplib import SocketAddressError, SocketPermissionError, ping
from sqlalchemy import inspect, text
from sqlalchemy.exc import SQLAlchemyError

from woninet.core.address_moves import find_address_moves
from woninet.core.alerts import AlertEngine, AlertRule
from woninet.core.collectors import PingCollector
from woninet.core.diagnostic import DiagnosticManager
from woninet.core.models import Device, MetricRecord, Network
from woninet.core.storage import StorageEngine
from woninet.database.engine import DatabaseEngine
from woninet.database.tables import AlertEventTable
from woninet.exc import PingUtilityNotFound
from woninet.utilities.config_file import convert_legacy_targets
from woninet.utilities.detect_gateway import get_default_gateway
from woninet.utilities.local_addresses import find_local_addresses
from woninet.utilities.update_configuration import update_config_json
from woninet.utilities.validation import (
    validate_arp_noise_limit,
    validate_availability_retention,
    validate_max_workers,
    validate_metric_retention,
    validate_networks,
)

core_logger = logging.getLogger("core")


class NetworkMonitorCore:
    """
    Central controller coordinating database initialization, telemetry
    collection, persistence, and heuristic alert processing.

    This class acts as the orchestrator for the network monitoring lifecycle,
    managing thread pools for asynchronous ICMP polling and interfacing with
    the database layer via SQLAlchemy.

    Attributes:
        local_ip (str | None): Address found by the default route lookup, or
            `None`. It is shown on the dashboard and never used as a source.
        networks (list[Network]): Groups of targets with their own optional
            source address and scan interval.
        arp_noise_limit (float): Statistical threshold for filtering jitter
            in ARP resolution timings.
        max_thread_workers (int): The concurrency limit for the
            `ThreadPoolExecutor` handling ICMP probes.
        database_engine (DatabaseEngine): The high-level wrapper for
            SQLAlchemy engine configuration.
        storage (StorageEngine): The Data Access Object (DAO) layer for
            CRUD operations on network metrics.
        alert_engine (AlertEngine): Logic processor for evaluating
            latency-based threshold breaches.
        candidate_devices (dict[str, Device]): Every monitored device, keyed by
            IP address.
        availability_retention_days (int): Number of days to retain availability
            data.
        metric_retention_days (int): Number of days to retain metric data.
        _last_prune (date | None): Date availability or metric data was
            last pruned, or `None` if pruning has not run yet.
        _stop_event (threading.Event): Primitive used to signal graceful
            shutdown to the background worker thread.
    """

    def __init__(
        self,
        local_ip: str | None,
        networks: list[dict] | None,
        arp_noise_limit: float,
        metric_retention_days: int,
        availability_retention_days: int,
        database_config: dict[str, str],
        max_thread_workers: int,
        alert_rules: dict,
        config_file_path: str,
        diagnostics: DiagnosticManager,
    ) -> None:
        """
        Initialize the monitor core and prepare the persistence layer.

        Args:
            local_ip (str | None): Address found by the default route lookup, or
                `None` if there is no default route. It is never used as a source.
            networks (list[dict] | None): The `networks` setting from config.json:
                groups of targets with their own source address and scan interval.
            arp_noise_limit (float): Threshold in milliseconds above which ARP
                fluctuations are treated as noise.
            metric_retention_days (int): Number of days to retain metric data.
            availability_retention_days (int): Number of days to retain availability
                data.
            database_config (dict[str, str]): The database configuration, including the
                database type and path.
            max_thread_workers (int): Maximum number of thread workers used to send ICMP pings.
            alert_rules (dict): Provided alert rules, loaded from config.json.
            config_file_path (str): Path to the config file to load.
            diagnostics (DiagnosticManager): Instance of DiagnosticManager to collect application's
                issues.
        """
        self._running: bool = False
        self._thread: threading.Thread | None = None
        self._stop_event: threading.Event = threading.Event()
        self._start_uptime = datetime.now()
        self._status: Literal["healthy", "degraded"] = "healthy"
        self.metric_retention_days: int = metric_retention_days
        self.availability_retention_days: int = availability_retention_days
        self._last_prune: date | None = None
        self._last_offline_check: datetime | None = None
        self.diagnostics = diagnostics
        self.local_ip: str | None = local_ip
        self.networks: list[Network] = []
        self.target_sources: dict[str, str] = {}
        self._networks_config: list[dict] | None = networks
        self._next_scan: dict[str, float] = {}
        self._reachability: dict[str, bool] = {}

        try:
            self.default_gateway: str = self.set_default_gateway()
        except Exception:
            self.default_gateway = "--"

        self.arp_noise_limit: float = arp_noise_limit
        self.max_thread_workers: int = max_thread_workers
        self.config_file_path: str = config_file_path
        self.database_type: str = database_config.get("type")
        self.database_path: str = database_config.get("path")

        try:
            # Initialize database
            self.database_engine = DatabaseEngine(
                database_type=self.database_type,
                database_path=self.database_path,
                diagnostics=self.diagnostics,
            )
            self.database_engine.init_db()
            self._engine = self.database_engine.get_database_engine()
            self.session_factory = self.database_engine.get_session_factory()
        except Exception:
            self.diagnostics.add_issue(
                component="monitor_core",
                code="DATABASE_FAILED",
                message="Database initialization failed",
            )
            self.set_status("degraded")
            return

        self.storage = StorageEngine(session_factory=self.session_factory)

        try:
            # Prevent TypeError between `str` and `int` or `float` by Updating values
            self.max_thread_workers = validate_max_workers(max_thread_workers)
            self.arp_noise_limit = validate_arp_noise_limit(arp_noise_limit)
            self.metric_retention_days = validate_metric_retention(
                metric_retention_days
            )
            self.availability_retention_days = validate_availability_retention(
                availability_retention_days
            )
        except (TypeError, ValueError) as e:
            self.diagnostics.add_issue(
                component="configuration",
                code="INVALID_CONFIG_VALUE",
                message=str(e),
                docs_url="https://github.com/woninet/woninet#configuration",
            )
            self.set_status("degraded")
            return

        try:
            self.candidate_devices = self.enumerate_candidate_devices()
            self._check_network_sources()
        except Exception as e:
            self.diagnostics.add_issue(
                component="monitor_core",
                code="IP_ENUMERATION_FAILED",
                message=f"Enumerating target IP address failed. {e}",
            )
            self.set_status("degraded")
            return

        self.ping_collector = PingCollector()

        self.alert_engine = AlertEngine(
            storage=self.storage,
            rules=[
                AlertRule(item["metric"], item["threshold"], item["consecutive_checks"])
                for item in alert_rules
            ],
        )

        self.consecutive_checks = {
            item["metric"]: item["consecutive_checks"] for item in alert_rules
        }

    def start(self) -> None:
        """
        Start the monitoring worker thread.
        """
        if self._running:
            return

        self._running = True
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self.worker_loop, name="woninet-worker", daemon=False
        )
        self._thread.start()
        core_logger.debug("Scan worker started")
        self.check_ping_preference()

    def stop(self) -> None:
        """
        Stop the monitoring worker thread.
        """
        if not self._running:
            return

        self._running = False
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3)
        core_logger.debug("Scan worker stopped")

    def worker_loop(self) -> None:
        """
        Main monitoring loop.
        Start the collectors and evaluate alerts.
        """
        try:
            while self._running and not self._stop_event.is_set():
                if not self._running or self._stop_event.is_set():
                    break

                cycle_started = datetime.now()
                cycle_checks: list[tuple[str, bool]] = []

                candidates = self.select_due_candidates() if self.is_healthy() else {}
                if candidates:
                    records_before = self.get_device_history()
                    scanned: list[Device] = []
                    for result in self.ping_collector.collect(
                        candidate_devices=candidates,
                        local_ip=self.local_ip,
                        device_records=records_before,
                        stop_event=self._stop_event,
                        arp_noise_limit=self.arp_noise_limit,
                        max_thread_workers=self.max_thread_workers,
                        sources=self.target_sources,
                    ):
                        try:
                            self.submit_to_history(
                                device=result.device,
                                metrics=[
                                    result.latency,
                                    result.packet_loss,
                                    result.jitter,
                                ],
                            )
                            if result.device is not None:
                                scanned.append(result.device)
                                cycle_checks.append(
                                    (result.device.ip, result.device.reachable)
                                )
                                self.alert_engine.evaluate(
                                    ip=result.device.ip,
                                    metrics_list=[
                                        result.latency,
                                        result.packet_loss,
                                        result.jitter,
                                    ],
                                    default_consecutive_checks={
                                        "latency": self.consecutive_checks["latency"],
                                        "packet_loss": self.consecutive_checks[
                                            "packet_loss"
                                        ],
                                        "jitter": self.consecutive_checks["jitter"],
                                    },
                                )
                        except AttributeError:
                            # If the tuple doesn't have enough values to unpack
                            pass
                    core_logger.debug(
                        f"Scan cycle finished in "
                        f"{(datetime.now() - cycle_started).total_seconds():.2f}s: "
                        f"{sum(up for _, up in cycle_checks)} of "
                        f"{len(cycle_checks)} addresses reachable"
                    )
                    self.log_reachability_changes(scanned)
                    self.record_availability(cycle_checks, cycle_started)
                    # An interrupted scan cannot show that an address is silent.
                    # Networks that were not due are unknown, not silent, so
                    # every monitored address is passed as `monitored`.
                    if not self._stop_event.is_set():
                        self.migrate_moved_devices(
                            records_before, scanned, self.candidate_devices
                        )
                    self.clean_up_database()
                    self.check_offline_devices()
                self._stop_event.wait(1)
        except (PermissionError, SocketPermissionError):
            core_logger.error("woninet requires root privileges to scan.")
        except SocketAddressError:
            core_logger.error("Network connection failed. Quitting.")
        except PingUtilityNotFound:
            core_logger.error("Couldn't find the ping command on PATH. Quitting.")
        except Exception as e:
            core_logger.error(f"Unexpected error in NetworkMonitorCore: {e}")
        finally:
            self.set_status("degraded")

    def migrate_moved_devices(
        self,
        records_before: list[Device],
        scanned: list[Device],
        candidates: dict[str, Device],
    ) -> None:
        """
        Move records of devices that changed IP address during the last scan.

        Metric, alert and availability history stays keyed by IP address.
        """
        found = find_address_moves(records_before, scanned, set(candidates))
        if not found:
            return

        macs = {old_ip: mac for old_ip, _, mac in found}
        moved = self.storage.move_devices([(old, new) for old, new, _ in found])
        for old_ip, new_ip in moved:
            core_logger.security(
                f"MAC {macs[old_ip]} moved from {old_ip} to {new_ip}; record migrated"
            )
            # Forget a cached MAC so it is not assigned to the next device.
            if old_ip in candidates and candidates[old_ip].mac == macs[old_ip]:
                candidates[old_ip].mac = None

        # Another device may already answer at an address that was left.
        left = {old for old, _ in moved} - {new for _, new in moved}
        for device in scanned:
            if device.ip in left and device.reachable:
                self.storage.store_device(device)

    def is_alive(self) -> bool:
        """
        Return the running state of monitor.
        """
        return self._running

    def is_healthy(self) -> bool:
        """
        Return the monitor status (`healthy`, `degraded`).
        """
        return self._status == "healthy"

    def set_status(self, status: Literal["healthy", "degraded"]) -> None:
        """
        Set the monitor status (`healthy`, `degraded`).

        Args:
            status: The monitor's current status

        Raises:
            ValueError: When the given status is not accepted (
                `healthy`, `degraded`).
        """
        if status not in ["healthy", "degraded"]:
            raise ValueError("Status value can be `healthy` or `degraded`.")

        self._status = status

    def get_device_history(self) -> list[Device]:
        """
        Return a list of all devices in the history.
        """
        return self.storage.list_device_history()

    def get_device(self, ip: str) -> Device | None:
        """
        Return a device for the given IP address or None if not found.

        Args:
            The IP address of device to look for.
        """
        return self.storage.fetch_device_info(ip=ip)

    def record_availability(
        self, checks: list[tuple[str, bool]], when: datetime
    ) -> None:
        """
        Record a finished scan cycle in the hourly availability counters.

        Args:
            checks (list[tuple[str, bool]]): List of tuples, indicating device IP
                address and reachability.
            when (datetime): Datetime when the scan cycle started.
        """
        if len(checks) >= 2 and not any(reachable for device, reachable in checks):
            core_logger.warning("No device responded during this scan cycle")
            return

        hour_start = when.replace(minute=0, second=0, microsecond=0)
        self.storage.record_availability(
            checks=checks, hour_start=hour_start, database_type=self.database_type
        )

    def get_availability(
        self,
        ip: str,
        days: int = 90,
        granularity: Literal["day", "hour"] = "day",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """
        Return availability statistics for a device over the requested period.

        The result contains one bucket per day or hour, along with aggregate
        uptime and check counts. Missing periods are included with zero checks.

        Args:
            ip: Device IP address.
            days: Number of days to include. For hourly granularity, this spans
                ``days * 24`` hourly buckets.
            granularity: Bucket size, either ``"day"`` or ``"hour"``.
            now: Reference datetime for the end of the period; defaults to the
                current local datetime.

        Returns:
            dict[str, Any]: A dictionary with the device IP, granularity, buckets, and summary.
                Each bucket includes its ISO-formatted start, check counts, and
                uptime percentage (or ``None`` when there are no checks).
        """
        now = now or datetime.now()

        if granularity == "hour":
            last = now.replace(minute=0, second=0, microsecond=0)
            starts = [last - timedelta(hours=i) for i in range(days * 24 - 1, -1, -1)]
            counters = self.storage.get_hourly_availability(ip, since=starts[0])
        else:
            today = now.date()
            starts = [today - timedelta(days=i) for i in range(days - 1, -1, -1)]
            counters = self.storage.get_daily_availability(
                ip, since=datetime.combine(starts[0], dt_time.min)
            )

        buckets = []
        total_checks = total_up = 0
        for start in starts:
            checks, up_checks = counters.get(start, (0, 0))
            total_checks += checks
            total_up += up_checks
            buckets.append(
                {
                    "start": start.isoformat(),
                    "checks": checks,
                    "up_checks": up_checks,
                    "uptime": round(up_checks * 100 / checks, 2) if checks else None,
                }
            )

        return {
            "ip": ip,
            "granularity": granularity,
            "buckets": buckets,
            "summary": {
                "uptime": round(total_up * 100 / total_checks, 2)
                if total_checks
                else None,
                "checks": total_checks,
            },
        }

    def prune_availability_and_metrics(self) -> None:
        """
        Delete counters and metrics older than their retention periods, at most
        once per day.
        """
        if self.availability_retention_days == 0 and self.metric_retention_days == 0:
            return
        today = date.today()
        if self._last_prune == today:
            return
        self._last_prune = today
        if self.availability_retention_days != 0:
            cutoff = datetime.now() - timedelta(days=self.availability_retention_days)
            removed = self.storage.delete_old_availability(cutoff=cutoff)
            core_logger.debug(
                f"Deleted {removed} availability records older than "
                f"{self.availability_retention_days} days"
            )
        if self.metric_retention_days != 0:
            metric_cutoff = datetime.now() - timedelta(days=self.metric_retention_days)
            removed = self.storage.delete_old_metrics(cutoff=metric_cutoff)
            core_logger.debug(
                f"Deleted {removed} metrics older than "
                f"{self.metric_retention_days} days"
            )

    def delete_stale_devices(self) -> None:
        """
        Remove stale device records from storage.

        Offline devices without a MAC address that are no longer monitored targets
        are deleted. Monitored targets are kept so that outages stay visible.
        """
        device_records = self.storage.list_device_history()
        for device in device_records:
            if (
                device.latency == 0
                and device.mac is None
                and device.ip not in self.candidate_devices
            ):
                self.storage.delete_device(device=device)
                core_logger.debug(f"Deleted the stale record of {device.ip}")

    def delete_stale_availability(self) -> None:
        """
        Remove stable availability records from storage.

        Availability records that are not found in the devices history are treated
        as stable.
        """
        ip_records = [device.ip for device in self.get_device_history()]
        availability_records = self.storage.list_availability()

        for record in availability_records:
            if record.device_ip not in ip_records:
                self.storage.delete_availability(record=record)

    def delete_stale_alert_states(self) -> None:
        """
        Remove stale alert states from storage.

        Alert state IP addresses that are not found in the devices history are treated
        as stale.
        """
        ip_records = [device.ip for device in self.get_device_history()]
        alert_state_records = self.storage.list_alert_states()

        for record in alert_state_records:
            if record.device_ip not in ip_records:
                self.storage.delete_alert_state(state=record)

    def clean_up_database(self) -> None:
        """
        Control methods responsible for deleting stale records for
        keeping the database clean.
        """
        self.prune_availability_and_metrics()
        self.delete_stale_devices()
        self.delete_stale_availability()
        self.delete_stale_alert_states()

    def check_offline_devices(self) -> None:
        """
        Mark devices as offline if they have not been seen within the past hour.
        This check runs at most once per hour.
        """
        now = datetime.now()
        if (
            self._last_offline_check is not None
            and self._last_offline_check.date == now.date
            and self._last_offline_check.hour == now.hour
        ):
            return
        self._last_offline_check = now

        self.storage.mark_offline_devices(now - timedelta(hours=1))

    def get_device_info(
        self, ip: str
    ) -> tuple[Device | None, dict[str, str] | None, list[AlertEventTable]]:
        """
        Retrieve device information and related alert data for a given IP address.

        Args:
            ip (str): IP address of the device to search for.

        Returns:
            tuple[Device|None,dict[str,str]|None,list[AlertEventTable]]:
                A tuple containing

                1. The found device, or `None` if no device exists for the given IP.
                2. The current alert state as `(metric_name, value)`, or `None` if no state exists.
                3. The last 10 alert events for the device, or an empty list if none exist.
        """
        device_info = self.storage.fetch_device_info(ip=ip)
        device_alert_state = self.storage.get_device_alert_state(ip=ip)
        recent_device_alert_events = self.storage.get_recent_device_alert_events(ip=ip)
        return (device_info, device_alert_state, recent_device_alert_events)

    def device_exists(self, ip: str) -> bool:
        """
        Return boolean indicating if device exists for a given IP address.
        """
        exists = self.storage.fetch_device_info(ip=ip)
        return bool(exists)

    def classify_recent_alert_events(
        self,
        limit: int = 10,
        offset: int = 0,
        ip: str | None = None,
        event_type: Literal["trigger", "recover"] | None = None,
    ) -> list[dict[str, Any]]:
        """
        Re-order and organize the recent alert events
        dictionary keys and values.

        Args:
            limit (int): Maximum number of alert events to retrieve.
            offset (int): Number of alert events to skip.
            ip (str): Filter events by device IP address. If None, include all devices.
            event_type (Literal["trigger", "recover"]): Filter events by type.
                If None, include all event types.
        """
        result = []
        for event in self.storage.get_recent_alert_events(
            limit=limit, offset=offset, ip=ip, event_type=event_type
        ):
            result.append(
                {
                    "device_ip": event.device_ip,
                    "id": event.id,
                    "metric": event.metric,
                    "event_type": event.event_type,
                    "value": event.value,
                    "timestamp": event.timestamp.isoformat(),
                }
            )
        return result

    def count_alert_events(
        self, ip: str, event_type: Literal["trigger", "recover"]
    ) -> int:
        """
        Return a count of all alert events.

        Args:
            ip (str): Filter events by device IP address. If None, include all devices.
            event_type (Literal["trigger", "recover"]): Filter events by type.
                If None, include all event types.
        """
        return self.storage.count_alert_events(ip=ip, event_type=event_type)

    def count_resources(self) -> tuple[int, int]:
        """
        Return number of devices and metrics in the history.
        """
        return self.storage.count_devices_and_metrics()

    def submit_to_history(self, device: str, metrics: list[MetricRecord]) -> None:
        """
        Handle storing new devices and metrics in history.
        """
        if isinstance(device, Device):
            self.storage.store_device(device=device)
        for metric in metrics:
            if isinstance(metric, MetricRecord) and metric.value is not None:
                self.storage.store_metric(metric=metric)

    def enumerate_candidate_devices(self) -> dict[str, Device]:
        """
        Build the networks from the `networks` setting, and create a
        candidate device for every address in them.

        This also rebuilds `networks`, `target_sources` and the scan schedule,
        so every network is due in the next cycle. A network without targets
        is valid and adds no device, and no networks indicate no enumeration.

        Returns:
            dict[str,Device]: Candidate devices, keyed by IP address.

        Raises:
            ValueError: If a network or its targets are not valid.
            TypeError: If the networks setting has the wrong type.
        """
        try:
            networks = validate_networks(self._networks_config)
        except (ValueError, TypeError) as e:
            self.diagnostics.add_issue(
                component="configuration",
                code="INVALID_IP_ADDRESS",
                message=f"Invalid `networks` in `config.json`. {e}",
            )
            raise
        self.target_sources = {
            ip: network.source
            for network in networks
            if network.source
            for ip in network.targets
        }
        self._next_scan = {}
        self.networks = networks
        for network in networks:
            core_logger.debug(
                f"Network {network.name!r}: {len(network.targets)} targets, "
                f"source={network.source or 'chosen by the system'}, "
                f"interval={network.interval:g}s"
            )
        return {ip: Device(ip=ip) for network in networks for ip in network.targets}

    def select_due_candidates(self) -> dict[str, Device]:
        """
        Return the devices of every network that is due for a scan, and
        schedule the next scan of those networks.

        A network with an interval of `0` is due in every cycle.

        Returns:
            dict[str, Device]: Devices to scan in this cycle, keyed by IP address.
        """
        now = time.monotonic()
        due: dict[str, Device] = {}
        due_networks: list[str] = []
        for network in self.networks:
            if now < self._next_scan.get(network.name, 0.0):
                continue
            self._next_scan[network.name] = now + network.interval
            due_networks.append(network.name)
            for ip in network.targets:
                if ip in self.candidate_devices:
                    due[ip] = self.candidate_devices[ip]
        if due:
            core_logger.debug(f"Scanning networks {due_networks}: {len(due)} targets")
        return due

    def log_reachability_changes(self, scanned: list[Device]) -> None:
        """
        Log every device that became reachable or unreachable since its previous
        scan. The first scan of a device is not a change.

        Args:
            scanned (list[Device]): Devices scanned in the last cycle.
        """
        for device in scanned:
            before = self._reachability.get(device.ip)
            if before is not None and before != device.reachable:
                core_logger.debug(
                    f"Device {device.ip} is now "
                    f"{'reachable' if device.reachable else 'unreachable'}"
                )
            self._reachability[device.ip] = device.reachable

    @staticmethod
    def find_unavailable_source(networks: list[Network]) -> str | None:
        """
        Find a source address that does not belong to this machine.

        Args:
            networks (list[Network]): Networks to check.

        Returns:
            str | None: A message naming the first network whose source address
            is not an address of this machine, or `None` if all of them are.
        """
        for network in networks:
            if network.source and not find_local_addresses([network.source]):
                return (
                    f"Source {network.source} of network {network.name!r} is not "
                    "an address of this machine."
                )
        return None

    def _check_network_sources(self) -> None:
        """
        Make sure every configured source address belongs to this machine.

        Must run after `enumerate_candidate_devices`, which builds `self.networks`.

        Raises:
            ValueError: If a source address is not assigned to this machine. The
                problem is also added to the diagnostics.
        """
        message = self.find_unavailable_source(self.networks)
        if message:
            self.diagnostics.add_issue(
                component="network_source",
                code="NETWORK_SOURCE_UNAVAILABLE",
                message=message,
            )
            raise ValueError(message)

    def load_config_json(self) -> dict:
        """
        Load the application's JSON configuration file.

        A file that still has `target_ip_list` is converted to `networks` in
        the returned data only. The file itself is upgraded, with a backup,
        when the application starts.

        Returns:
            dict: Parsed configuration data.
        """
        with open(self.config_file_path) as file:
            config = json.load(file)
        convert_legacy_targets(config)
        return config

    def update_configuration(
        self,
        max_workers: int | None,
        arp_noise_limit: float | None,
        networks: list[dict] | None,
        metric_retention_days: int | None = None,
        availability_retention_days: int | None = None,
    ) -> None:
        """
        Update and persist the supplied configuration values.

        Values set to `None` are left unchanged. After updating the JSON
        configuration file, update the corresponding runtime attributes.
        Nothing is saved if a value is invalid.

        Args:
            max_workers (int | None): Maximum number of worker threads, or
                `None` to leave the current value unchanged.
            arp_noise_limit (float | None): ARP noise limit, or `None` to
                leave the current value unchanged.
            networks (list[dict] | None): The complete list of networks, which
                replaces the current one, `[]` to stop scanning, or `None` to leave
                the current value unchanged. The monitor starts using it in the
                next cycle.
            metric_retention_days (int | None): Number of days to retain metric data, or `None`
                to leave the current value unchanged.
            availability_retention_days (int | None): Number of days to retain availability data, or
                `None` to leave the current value unchanged.

        Raises:
            ValueError: If a value is invalid, or a source address does not
                belong to this machine.
            TypeError: If a value has the wrong type.
        """
        if networks is not None:
            # Reject an unusable source now. Saving it would stop the monitor at
            # the next start.
            message = self.find_unavailable_source(validate_networks(networks))
            if message:
                raise ValueError(message)

        update_config_json(
            self.config_file_path,
            max_workers,
            arp_noise_limit,
            networks,
            metric_retention_days,
            availability_retention_days,
        )
        if not self.is_healthy():
            # The caller restarts the monitor to load the repaired file.
            return

        if max_workers is not None:
            self.max_thread_workers = int(max_workers)
        if arp_noise_limit is not None:
            self.arp_noise_limit = float(arp_noise_limit)
        if metric_retention_days is not None:
            self.metric_retention_days = int(metric_retention_days)
        if availability_retention_days is not None:
            self.availability_retention_days = int(availability_retention_days)

        saved = [
            name
            for name, value in (
                ("max_workers", max_workers),
                ("arp_noise_limit", arp_noise_limit),
                ("networks", networks),
                ("metric_retention_days", metric_retention_days),
                ("availability_retention_days", availability_retention_days),
            )
            if value is not None
        ]
        core_logger.debug(f"Settings saved: {', '.join(saved) or 'no changes'}")

        if networks is not None:
            self._networks_config = self.load_config_json().get("networks")
            self.candidate_devices = self.enumerate_candidate_devices()
            self._reachability = {
                ip: reachable
                for ip, reachable in self._reachability.items()
                if ip in self.candidate_devices
            }

    def uptime(self) -> int:
        """
        Calculate the uptime of program from the initialization of the
        NetworkMonitorCore class.

        Returns:
            int: Uptime in seconds.
        """
        uptime_seconds = datetime.now() - self._start_uptime
        return uptime_seconds.seconds

    def get_database_type(self) -> str | None:
        """
        Return the database engine type, provided in the configuration file
        (e.g., `SQLite` or `PostgreSQL`).
        """
        return self.database_type

    def database_health(self) -> dict[str, str]:
        """
        Check the health status of the database.

        Returns:
            dict[str,str]: A dictionary with two keys

            - 'connection': 'ok' if executing `SELECT 1` succeeds, otherwise 'error'.
            - 'schema': 'ok' if database table inspection succeeds, otherwise 'error'.
            If the database connection fails, this value is 'unknown'.
        """
        result = {
            "connection": "error",
            "schema": "unknown",
        }
        try:
            # Check connection
            with self._engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            result["connection"] = "ok"

            # Check tables existence
            inspect_engine = inspect(self._engine)
            tables = inspect_engine.get_table_names()
            required = {"devices", "metrics"}
            if required.issubset(set(tables)):
                result["schema"] = "ok"
            else:
                result["schema"] = "error"
        except SQLAlchemyError:
            # Keep default values
            pass

        return result

    def check_ping_preference(self) -> None:
        """
        Check that privileged ICMP sockets work, and warn if the slower system
        `ping` command has to be used instead.
        """
        try:
            ping(
                source="127.0.0.1",
                address="127.0.0.1",
                timeout=1,
                count=1,
                privileged=True,
                interval=1,
            )
        except SocketPermissionError:
            core_logger.warning(
                "Privileged ICMP is unavailable. Falling back to the system 'ping' "
                "command. The fallback typically works without CAP_NET_RAW or root "
                "privileges but is generally slower because it launches an external "
                "process. To restore native ICMP support, grant CAP_NET_RAW to "
                "Python: sudo setcap cap_net_raw=eip $(which python3)"
            )
        else:
            core_logger.debug("Privileged ICMP is available")

    def set_default_gateway(self) -> str:
        """
        A wrapper to set the default gateway using the `get_default_gateway()`
        utility.
        """
        return get_default_gateway(self.diagnostics)
